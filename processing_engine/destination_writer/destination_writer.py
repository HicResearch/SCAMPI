import yaml
import datetime
import shutil
import os
import mysql
import sqlalchemy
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
                        shutil.copyfile(RelativeFileArchiveURI.split('!')[0],destination_file)
                        written_archives.append(RelativeFileArchiveURI.split('!')[0])
            else:
                destination_file = get_destination_location(row,destination)
                if destination_file is not None:
                    shutil.copyfile(RelativeFileArchiveURI,destination_file)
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
