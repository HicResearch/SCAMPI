import os
import shutil
import tempfile
import zipfile
 
import pydicom
import py7zr
from pydicom.misc import is_dicom
from PIL import Image
from presidio_image_redactor import DicomImageRedactorEngine

def _get_redactor_engine():
    engine = DicomImageRedactorEngine()
    return engine

def redact_dicom_file(source_path, destination_path):
    source_path = os.path.abspath(source_path)
    destination_path = os.path.abspath(destination_path)

    if os.path.normcase(source_path) == os.path.normcase(destination_path):
        raise ValueError("DICOM redaction must write to a different file than its source.")

    temp_directory = os.path.dirname(destination_path)
    os.makedirs(temp_directory, exist_ok=True)
    if not is_dicom(source_path):
        shutil.copyfile(source_path, destination_path)
        return False        

    dataset = pydicom.dcmread(source_path)
    if "PixelData" not in dataset:
        shutil.copyfile(source_path, destination_path)
        return False

    redacted_dataset,bboxes = _get_redactor_engine().redact_and_return_bbox(dataset, fill="contrast")
    redacted_dataset.save_as(destination_path)
    return len(bboxes) >0

def redact_archive_file(source_path, destination_path):
    source_path = os.path.abspath(source_path)
    destination_path = os.path.abspath(destination_path)
    if os.path.normcase(source_path) == os.path.normcase(destination_path):
        raise ValueError("Archive redaction must write to a different file than its source.")

    destination_directory = os.path.dirname(destination_path)
    os.makedirs(destination_directory, exist_ok=True)
    archive_descriptor, temporary_archive = tempfile.mkstemp(
        dir=destination_directory, suffix=".7z"
    )
    os.close(archive_descriptor)

    try:
        with tempfile.TemporaryDirectory() as temporary_directory:
            if source_path.lower().endswith(".zip"):
                _redact_zip_archive(
                    source_path, temporary_archive, temporary_directory
                )
            elif source_path.lower().endswith(".7z"):
                _redact_7z_archive(
                    source_path, temporary_archive, temporary_directory
                )
            else:
                raise ValueError(f"Unsupported archive format: {source_path}")
        os.replace(temporary_archive, destination_path)
    finally:
        if os.path.exists(temporary_archive):
            os.remove(temporary_archive)


def _redact_member(source_path, temporary_directory, index):
    extension = os.path.splitext(source_path)[1]
    staged_source = os.path.join(temporary_directory, f"source-{index}{extension}")
    staged_output = os.path.join(temporary_directory, f"output-{index}{extension}")
    shutil.copyfile(source_path, staged_source)
    redact_dicom_file(staged_source, staged_output)
    with open(staged_output, "rb") as member:
        return member.read()


def _redact_zip_archive(source_path, destination_path, temporary_directory):
    with zipfile.ZipFile(source_path, "r") as source_archive:
        with zipfile.ZipFile(destination_path, "w") as destination_archive:
            for index, member in enumerate(source_archive.infolist()):
                if member.is_dir():
                    destination_archive.writestr(member, b"")
                    continue
                staged_source = os.path.join(temporary_directory, f"source-{index}")
                with open(staged_source, "wb") as staged_file:
                    staged_file.write(source_archive.read(member))
                content = _redact_member(staged_source, temporary_directory, index)
                destination_archive.writestr(member, content)


def _redact_7z_archive(source_path, destination_path, temporary_directory):
    extracted_directory = os.path.join(temporary_directory, "extracted")
    output_directory = os.path.join(temporary_directory, "output")
    os.makedirs(extracted_directory)
    os.makedirs(output_directory)

    with py7zr.SevenZipFile(source_path, "r") as source_archive:
        source_archive.extractall(path=extracted_directory)

    with py7zr.SevenZipFile(destination_path, "w") as destination_archive:
        for root, directories, filenames in os.walk(extracted_directory):
            directories[:] = [
                directory
                for directory in directories
                if not os.path.islink(os.path.join(root, directory))
            ]
            for filename in filenames:
                source_file = os.path.join(root, filename)
                if os.path.islink(source_file):
                    continue
                relative_path = os.path.relpath(source_file, extracted_directory)
                output_file = os.path.join(output_directory, relative_path)
                os.makedirs(os.path.dirname(output_file), exist_ok=True)
                redact_dicom_file(source_file, output_file)
                destination_archive.write(
                    output_file, arcname=relative_path.replace(os.sep, "/")
                )    