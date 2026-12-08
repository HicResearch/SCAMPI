import yaml
import datetime
import shutil
import os
import mysql
import sqlalchemy
import pydicom
import py7zr
import tempfile
import zipfile
import hashlib
from faker import Faker
from pydicom.errors import InvalidDicomError


DEFAULT_REDACT_TAGS = {
    "AccessionNumber",
    "InstitutionAddress",
    "InstitutionName",
    "InstitutionalDepartmentName",
    "OperatorsName",
    "PatientAddress",
    "PatientBirthDate",
    "PatientID",
    "PatientName",
    "PatientTelephoneNumbers",
    "PerformingPhysicianName",
    "ReferringPhysicianName",
    "RequestingPhysician",
    "RequestingService",
    "StudyID",
}

def _redaction_settings(config):
    files_config = config.get("destination", {}).get("files", {})
    if not files_config.get("redact_dicom", False):
        return False, set(), False, "redact", ""
    tags = files_config.get("redact_tags")
    if tags is None:
        tags = DEFAULT_REDACT_TAGS
    return (
        True,
        set(tags),
        files_config.get("remove_private_tags", True),
        files_config.get("anonymisation_method", "redact").lower(),
        str(files_config.get("anonymisation_seed", "")),
    )


def _fake_patient_profile(patient_identifier, anonymisation_seed):
    seed_material = f"{anonymisation_seed}\0{patient_identifier}"
    digest = hashlib.sha256(seed_material.encode()).digest()
    fake = Faker()
    fake.seed_instance(int.from_bytes(digest, "big"))
    name = fake.name().replace("\n", " ")
    name_parts = name.split(maxsplit=1)
    dicom_name = (
        f"{name_parts[1]}^{name_parts[0]}" if len(name_parts) == 2 else name
    )
    birth_date = fake.date_of_birth(minimum_age=18, maximum_age=90)
    address = fake.address().replace("\n", ", ")[:64]
    phone = "".join(character for character in fake.phone_number() if character.isdigit())
    return {
        "PatientName": dicom_name[:64],
        "PatientID": f"SCAMPI{digest.hex()[:12].upper()}",
        "PatientBirthDate": birth_date.strftime("%Y%m%d"),
        "PatientAddress": address,
        "PatientTelephoneNumbers": phone[:16],
    }


def _hidden_value(element, patient_identifier, anonymisation_seed):
    """Return a stable, type-valid, non-identifying replacement."""
    profile = _fake_patient_profile(patient_identifier, anonymisation_seed)
    if element.keyword in profile:
        replacement = profile[element.keyword]
    else:
        replacement = None

    replacements = {
        "DA": "19000101",
        "DT": "19000101000000",
        "TM": "000000",
        "AS": "000Y",
        "IS": "0",
        "DS": "0",
        "UI": (
            "2.25."
            f"{int(hashlib.sha256(str(element.value).encode()).hexdigest(), 16) % 10**38}"
        ),
    }
    if replacement is None:
        replacement = replacements.get(element.VR, "ANONYMOUS")
    if element.VM > 1:
        return [replacement] * element.VM
    return replacement


def redact_dataset(dataset, config):
    enabled, redact_tags, remove_private_tags, method, anonymisation_seed = (
        _redaction_settings(config)
    )
    if not enabled:
        return dataset
    if method not in {"redact", "hide_in_plain_sight"}:
        raise ValueError(f"Unsupported DICOM anonymisation method: {method}")

    if remove_private_tags:
        dataset.remove_private_tags()
    patient_identifier = str(dataset.get("PatientID", ""))

    def redact(data):
        for element in list(data):
            if element.VR == "SQ":
                for item in element.value:
                    redact(item)
            elif element.keyword in redact_tags:
                if method == "hide_in_plain_sight":
                    element.value = _hidden_value(
                        element, patient_identifier, anonymisation_seed
                    )
                else:
                    del data[element.tag]

    redact(dataset)
    return dataset


def _redact_archive(source, destination, config, logger):
    with tempfile.TemporaryDirectory() as staging_directory:
        if source.lower().endswith(".zip") and zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as archive:
                archive.extractall(staging_directory)
            with zipfile.ZipFile(destination, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
                for root, _, filenames in os.walk(staging_directory):
                    for filename in filenames:
                        path = os.path.join(root, filename)
                        write_destination_file(path, path, config, logger)
                        archive.write(path, os.path.relpath(path, staging_directory))
            return

        if source.lower().endswith(".7z"):
            with py7zr.SevenZipFile(source, mode="r") as archive:
                archive.extractall(staging_directory)
            for root, _, filenames in os.walk(staging_directory):
                for filename in filenames:
                    path = os.path.join(root, filename)
                    write_destination_file(path, path, config, logger)
            with py7zr.SevenZipFile(destination, mode="w") as archive:
                archive.writeall(staging_directory, arcname="")
            return

        shutil.copyfile(source, destination)


def write_destination_file(source, destination, config, logger):
    enabled, _, _, _, _ = _redaction_settings(config)
    if not enabled:
        shutil.copyfile(source, destination)
        return

    if source.lower().endswith((".zip", ".7z")):
        _redact_archive(source, destination, config, logger)
        return

    if os.path.abspath(source) == os.path.abspath(destination):
        try:
            dataset = pydicom.dcmread(source)
        except InvalidDicomError:
            return
        redact_dataset(dataset, config)
        dataset.save_as(destination)
        return

    try:
        dataset = pydicom.dcmread(source)
    except InvalidDicomError:
        shutil.copyfile(source, destination)
        return

    redact_dataset(dataset, config)
    dataset.save_as(destination)
def get_destination_location(row,destination):
    if('!' in row['RelativeFileArchiveURI']):
        return os.path.join(destination,row['RelativeFileArchiveURI'].split('!')[0].strip('/').split('/')[-1])
    return os.path.join(destination,row['RelativeFileArchiveURI'].strip('/').split('/')[-1])

def _source_relative_path(uri, sources):
    uri_path = os.path.abspath(uri)
    for source in sources.values():
        if source.get("type") != "filesystem" or not source.get("directory"):
            continue
        source_path = os.path.abspath(os.path.expanduser(source["directory"]))
        try:
            if os.path.commonpath([uri_path, source_path]) == source_path:
                return os.path.relpath(uri_path, source_path)
        except ValueError:
            continue
    return None

def write_file(config,logger,dataframe):
    start_time = datetime.datetime.now(datetime.UTC)
    files_config = config.get('destination', {}).get('files', {})
    destination_directory = files_config.get('directory')
    if not destination_directory:
        logger.info({
            "message": "No file destination configured; skipping file copy",
            "timestamp": datetime.datetime.now(datetime.UTC).timestamp()
        })
        return

    destination = os.path.expanduser(destination_directory)
    os.makedirs(destination, exist_ok=True)

    if files_config.get('compress', False):
        logger.info({
            "message": f"Files were written to the compressed archive in {destination}",
            "timestamp": datetime.datetime.now(datetime.UTC).timestamp()
        })
        return

    written_archives = []

    for _, row in dataframe.iterrows():
         RelativeFileArchiveURI = row.get("RelativeFileArchiveURI")
         if RelativeFileArchiveURI is not None:
            if '!' in RelativeFileArchiveURI: #archive
                if(RelativeFileArchiveURI.split('!')[0] in written_archives):
                    continue
                else:
                    destination_file = get_destination_location(row,destination).split('!')[0]
                    if destination_file is not None:
                        write_destination_file(
                            RelativeFileArchiveURI.split("!")[0],
                            destination_file,
                            config,
                            logger,
                        )
                        written_archives.append(RelativeFileArchiveURI.split('!')[0])
            else:
                destination_file = get_destination_location(row,destination)
                if destination_file is not None:
                    write_destination_file(
                        RelativeFileArchiveURI,
                        destination_file,
                        config,
                        logger,
                    )
    end_time = datetime.datetime.now(datetime.UTC)
    logger.info({
        "message":f"Wrote {len(dataframe.index)} files in {(end_time-start_time).total_seconds()} seconds",
        "timestamp": datetime.datetime.now(datetime.UTC).timestamp()
    })


def write_metadata(config,logger, table_name, dataframe):
    df_to_write = dataframe.copy(deep=True);
    dbType =  config['destination']['metadata']['dbType']
    index = config['destination']['metadata']['index']
    files_config = config.get('destination', {}).get('files', {})
    destination_directory = files_config.get('directory')
    compress = files_config.get('compress', False) and bool(destination_directory)
    metadata_directory = files_config.get('metadata_directory')
    if 'RelativeFileArchiveURI' in df_to_write and (
        destination_directory or metadata_directory
    ):
        destination = (
            os.path.expanduser(destination_directory)
            if destination_directory
            else None
        )
        for index, row in df_to_write.iterrows():
            uri = row.get("RelativeFileArchiveURI")
            if uri is None:
                continue
            if compress:
                archive_path, member = uri.split('!',1)
                if metadata_directory:
                    relative_path = archive_path.replace(destination,metadata_directory)#os.path.relpath(archive_path, destination)
                    archive_path = os.path.join(
                        os.path.expanduser(metadata_directory), relative_path
                    )
                destination_file = f"{archive_path}!{member}"
            elif destination:
                destination_file = os.path.join(
                    destination, "/".join(uri.strip('/').split("/")[1:])
                )
                if metadata_directory:
                    relative_path = _source_relative_path(
                        uri, config.get("sources", {})
                    )
                    if relative_path is None:
                        relative_path = os.path.relpath(destination_file, destination)
                    destination_file = os.path.join(
                        os.path.expanduser(metadata_directory), relative_path
                    )
            elif metadata_directory:
                relative_path = _source_relative_path(
                    uri, config.get("sources", {})
                )
                if relative_path is None:
                    continue
                destination_file = os.path.join(
                    os.path.expanduser(metadata_directory), relative_path
                )
            else:
                continue

            df_to_write.at[index, "RelativeFileArchiveURI"] = destination_file.replace("\\", "/")

    if dbType == 'MSSQL':
        logger.debug({
            "message": f"Writing {df_to_write.shape[0]} records to {table_name}",
            "timestamp": datetime.datetime.now(datetime.UTC).timestamp() 
        })
        try:
            df_to_write.to_sql(table_name,config['destination']['metadata']['connectionString'],if_exists="append",index=False,index_label=index,
            dtype= { 'datefld': sqlalchemy.DateTime(), 
                    'intfld':  sqlalchemy.types.INTEGER(),
                    'strfld': sqlalchemy.types.NVARCHAR(length=255),
                    'floatfld': sqlalchemy.types.Float(precision=3, asdecimal=True),
                    'booleanfld': sqlalchemy.types.Boolean}                   
            )
            logger.debug({
                "message": f"Finished writing {df_to_write.shape[0]} records to {table_name}",
                "timestamp": datetime.datetime.now(datetime.UTC).timestamp()
            })
        except Exception as e:
            logger.error({
                "message": e,
                "timestamp": datetime.datetime.now(datetime.UTC).timestamp()
            })
    else:
        logger.info({
            "message": f"{dbType} not implemented",
            "timestamp": datetime.datetime.now(datetime.UTC).timestamp() 
        })



def destination_writer(config, logger, table_name,dataframe):
    write_metadata(config,logger, table_name,dataframe)
    if 'RelativeFileArchiveURI' in dataframe:
        write_file(config, logger,dataframe)
