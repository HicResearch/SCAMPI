from unittest.mock import Mock, patch
import pandas as pd
import pytest
import pydicom
import zipfile
from pydicom.dataset import FileDataset, FileMetaDataset

from destination_writer.destination_writer import (
    destination_writer,
    get_destination_location,
    redact_dataset,
    write_file,
    write_metadata,
)


def _write_test_dicom(path):
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = pydicom.uid.CTImageStorage
    file_meta.MediaStorageSOPInstanceUID = "1.2.3.4"
    file_meta.TransferSyntaxUID = pydicom.uid.ExplicitVRLittleEndian
    dataset = FileDataset(path, {}, file_meta=file_meta, preamble=b"\0" * 128)
    dataset.PatientName = "Sensitive^Patient"
    dataset.PatientID = "SECRET"
    dataset.StudyID = "STUDY-1"
    dataset.StudyDescription = "Keep this clinical value"
    dataset.add_new(0x00110010, "LO", "private value")
    dataset.save_as(path)


def test_write_metadata_bad_connection():
    logger = Mock()
    config = {
        "destination":{
            "metadata":{
                "dbType":"MSSQL",
                "connectionString":"",
                "index":"test"
            }
        }
    }
    table_name="test_write_metadata"
    dataframe = pd.DataFrame()
    dataframe.insert(0,"test",[1])
    destination_writer(config,logger,table_name,dataframe)
    logger.debug.assert_called_once()
    assert logger.debug.call_args.args[0]["message"] == f"Writing 1 records to {table_name}"
    logger.error.assert_called_once()


def test_write_metadata_db_not_implemented():
    logger = Mock()
    config = {
        "destination":{
            "metadata":{
                "dbType":"Junk",
                "connectionString":"",
                "index":"test"
            }
        }
    }
    table_name="test_write_metadata"
    dataframe = pd.DataFrame()
    dataframe.insert(0,"test",[1])
    destination_writer(config,logger,table_name,dataframe)
    logger.debug.assert_not_called()
    logger.info.assert_called_once()
    assert logger.info.call_args.args[0]["message"] == f"Junk not implemented"


# ── write_metadata: MSSQL success path ────────────────────────────────────

def test_write_metadata_mssql_logs_finished_on_success(monkeypatch):
    """Both 'Writing' and 'Finished writing' debug logs are emitted when to_sql succeeds."""
    monkeypatch.setattr(pd.DataFrame, "to_sql", lambda *a, **kw: None)

    logger = Mock()
    config = {
        "destination": {
            "metadata": {"dbType": "MSSQL", "connectionString": "fake_conn", "index": "id"},
        }
    }
    df = pd.DataFrame({"PatientID": ["PAT001"]})

    write_metadata(config, logger, "TestTable", df)

    assert logger.debug.call_count == 2
    messages = [c.args[0]["message"] for c in logger.debug.call_args_list]
    assert any("Finished writing" in m for m in messages)
    assert any("Writing" in m for m in messages)


# ── destination_writer: write_file routing ────────────────────────────────

def test_destination_writer_calls_write_file_when_rfau_column_present(monkeypatch):
    """destination_writer routes to write_file when RelativeFileArchiveURI is a column."""
    mock_write_file = Mock()
    mock_write_metadata = Mock()
    monkeypatch.setattr("destination_writer.destination_writer.write_file", mock_write_file)
    monkeypatch.setattr("destination_writer.destination_writer.write_metadata", mock_write_metadata)

    config = {}
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": ["/some/path/file.dcm"]})

    destination_writer(config, logger, "SomeTable", df)

    mock_write_metadata.assert_called_once_with(config, logger, "SomeTable", df)
    mock_write_file.assert_called_once_with(config, logger, df)


# ── write_file ────────────────────────────────────────────────────────────────

def test_write_file_copies_files_to_destination(monkeypatch):
    """write_file calls shutil.copyfile for each row and logs timing/count."""
    mock_copyfile = Mock()
    mock_get_dest = Mock(return_value="/dest/file.dcm")
    monkeypatch.setattr("destination_writer.destination_writer.shutil.copyfile", mock_copyfile)
    monkeypatch.setattr("destination_writer.destination_writer.get_destination_location", mock_get_dest)
    monkeypatch.setattr("destination_writer.destination_writer.os.makedirs", Mock())

    config = {"destination": {"files": {"directory": "/dest"}}}
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": ["/src/file.dcm"]})

    write_file(config, logger, df)

    mock_copyfile.assert_called_once_with("/src/file.dcm", "/dest/file.dcm")
    logger.info.assert_called_once()
    assert "Wrote 1 files" in logger.info.call_args.args[0]["message"]


def test_write_file_redacts_destination_dicom_without_changing_source(tmp_path):
    source_directory = tmp_path / "source"
    source_directory.mkdir()
    source = source_directory / "image.dcm"
    _write_test_dicom(str(source))
    config = {
        "destination": {
            "files": {
                "directory": str(tmp_path),
                "redact_dicom": True,
            }
        }
    }

    source_uri = str(source).replace("\\", "/")
    write_file(config, Mock(), pd.DataFrame({"RelativeFileArchiveURI": [source_uri]}))

    destination = tmp_path / "image.dcm"
    source_dataset = pydicom.dcmread(str(source))
    destination_dataset = pydicom.dcmread(str(destination))
    assert source_dataset.PatientName == "Sensitive^Patient"
    assert source_dataset.PatientID == "SECRET"
    assert "PatientName" not in destination_dataset
    assert "PatientID" not in destination_dataset
    assert "StudyID" not in destination_dataset
    assert (0x0011, 0x0010) not in destination_dataset
    assert destination_dataset.StudyDescription == "Keep this clinical value"


def test_redact_dataset_uses_configured_tags_and_preserves_other_tags():
    dataset = pydicom.Dataset()
    dataset.PatientName = "Sensitive^Patient"
    dataset.PatientID = "SECRET"
    dataset.StudyDescription = "Keep this clinical value"

    redact_dataset(
        dataset,
        {
            "destination": {
                "files": {
                    "redact_dicom": True,
                    "redact_tags": ["PatientName"],
                    "remove_private_tags": False,
                }
            }
        },
    )

    assert "PatientName" not in dataset
    assert dataset.PatientID == "SECRET"
    assert dataset.StudyDescription == "Keep this clinical value"


def test_redact_dataset_can_hide_identifiers_in_plain_sight():
    config = {
        "destination": {
            "files": {
                "redact_dicom": True,
                "anonymisation_method": "hide_in_plain_sight",
                "anonymisation_seed": "test-seed",
                "remove_private_tags": False,
                "redact_tags": [
                    "PatientName",
                    "PatientID",
                    "PatientBirthDate",
                    "PatientAddress",
                    "PatientTelephoneNumbers",
                ],
            }
        }
    }
    first = pydicom.Dataset()
    first.PatientName = "Sensitive^Patient"
    first.PatientID = "SECRET"
    first.PatientBirthDate = "19800102"
    first.PatientAddress = "Original address"
    first.PatientTelephoneNumbers = "0123456789"
    first.StudyDescription = "Keep this clinical value"

    second = pydicom.Dataset()
    second.PatientName = "Another^Image"
    second.PatientID = "SECRET"
    second.PatientBirthDate = "19700101"
    second.PatientAddress = "Another original address"
    second.PatientTelephoneNumbers = "0198765432"

    different_patient = pydicom.Dataset()
    different_patient.PatientID = "OTHER"
    different_patient.PatientName = "Other^Patient"

    redact_dataset(first, config)
    redact_dataset(second, config)
    redact_dataset(different_patient, config)

    assert first.PatientName == second.PatientName
    assert first.PatientID == second.PatientID
    assert first.PatientBirthDate == second.PatientBirthDate
    assert first.PatientAddress == second.PatientAddress
    assert first.PatientTelephoneNumbers == second.PatientTelephoneNumbers
    assert first.PatientID != "SECRET"
    assert first.PatientName != "Sensitive^Patient"
    assert first.PatientID != different_patient.PatientID
    assert first.PatientName != different_patient.PatientName
    assert first.StudyDescription == "Keep this clinical value"

    different_seed_config = {
        **config,
        "destination": {
            **config["destination"],
            "files": {
                **config["destination"]["files"],
                "anonymisation_seed": "different-seed",
            },
        },
    }
    seeded_dataset = pydicom.Dataset()
    seeded_dataset.PatientID = "SECRET"
    seeded_dataset.PatientName = "Sensitive^Patient"
    redact_dataset(seeded_dataset, different_seed_config)
    assert seeded_dataset.PatientID != first.PatientID
    assert seeded_dataset.PatientName != first.PatientName


def test_redact_dataset_rejects_unknown_anonymisation_method():
    with pytest.raises(ValueError, match="Unsupported DICOM anonymisation method"):
        redact_dataset(
            pydicom.Dataset(),
            {
                "destination": {
                    "files": {
                        "redact_dicom": True,
                        "anonymisation_method": "unknown",
                    }
                }
            },
        )


def test_write_file_redacts_dicom_members_in_zip_destination(tmp_path):
    source_dicom = tmp_path / "image.dcm"
    _write_test_dicom(str(source_dicom))
    source_archive = tmp_path / "images.zip"
    with zipfile.ZipFile(source_archive, "w") as archive:
        archive.write(source_dicom, "nested/image.dcm")

    destination_directory = tmp_path / "destination"
    config = {
        "destination": {
            "files": {
                "directory": str(destination_directory),
                "redact_dicom": True,
            }
        }
    }
    source_uri = str(source_archive).replace("\\", "/")
    write_file(
        config,
        Mock(),
        pd.DataFrame({"RelativeFileArchiveURI": [source_uri + "!nested/image.dcm"]}),
    )

    with zipfile.ZipFile(destination_directory / "images.zip") as archive:
        archive.extract("nested/image.dcm", tmp_path / "extracted")
    destination_dataset = pydicom.dcmread(tmp_path / "extracted" / "nested" / "image.dcm")
    assert "PatientName" not in destination_dataset
    assert destination_dataset.StudyDescription == "Keep this clinical value"


def test_write_file_does_not_copy_individual_files_when_compress_is_enabled(monkeypatch):
    mock_copyfile = Mock()
    monkeypatch.setattr("destination_writer.destination_writer.shutil.copyfile", mock_copyfile)
    monkeypatch.setattr("destination_writer.destination_writer.os.makedirs", Mock())

    config = {"destination": {"files": {"directory": "/dest", "compress": True}}}
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": ["/src/file.dcm"]})

    write_file(config, logger, df)

    mock_copyfile.assert_not_called()


def test_write_file_skips_copy_when_file_destination_is_not_configured(monkeypatch):
    mock_copyfile = Mock()
    monkeypatch.setattr("destination_writer.destination_writer.shutil.copyfile", mock_copyfile)

    config = {"destination": {"metadata": {}}}
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": ["/src/file.dcm"]})

    write_file(config, logger, df)

    mock_copyfile.assert_not_called()
    assert "No file destination configured" in logger.info.call_args.args[0]["message"]


def test_write_metadata_preserves_compressed_archive_uri(monkeypatch):
    written_dataframes = []
    monkeypatch.setattr(
        pd.DataFrame,
        "to_sql",
        lambda dataframe, *args, **kwargs: written_dataframes.append(dataframe.copy()),
    )
    config = {
        "destination": {
            "files": {"directory": "/dest", "compress": True},
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        }
    }
    logger = Mock()
    archive_uri = "20261105.7z!scans/image.dcm"

    write_metadata(config, logger, "TestTable", pd.DataFrame({"RelativeFileArchiveURI": [archive_uri]}))

    assert written_dataframes[0]["RelativeFileArchiveURI"].iloc[0] == archive_uri


def test_write_metadata_preserves_source_uri_without_file_destination(monkeypatch):
    written_dataframes = []
    monkeypatch.setattr(
        pd.DataFrame,
        "to_sql",
        lambda dataframe, *args, **kwargs: written_dataframes.append(dataframe.copy()),
    )
    config = {
        "destination": {
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        }
    }
    source_uri = "/source/subdir/instance.dcm"

    write_metadata(
        config, Mock(), "TestTable", pd.DataFrame({"RelativeFileArchiveURI": [source_uri]})
    )

    assert written_dataframes[0]["RelativeFileArchiveURI"].iloc[0] == source_uri


def test_write_metadata_uses_metadata_directory_without_file_destination(monkeypatch):
    written_dataframes = []
    monkeypatch.setattr(
        pd.DataFrame,
        "to_sql",
        lambda dataframe, *args, **kwargs: written_dataframes.append(dataframe.copy()),
    )
    config = {
        "sources": {"images": {"type": "filesystem", "directory": "/source"}},
        "destination": {
            "files": {"metadata_directory": "/metadata"},
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        },
    }

    write_metadata(
        config,
        Mock(),
        "TestTable",
        pd.DataFrame({"RelativeFileArchiveURI": ["/source/subdir/instance.dcm"]}),
    )

    assert written_dataframes[0]["RelativeFileArchiveURI"].iloc[0] == (
        "/metadata/subdir/instance.dcm"
    )


@pytest.mark.parametrize(
    ("compress", "uri", "expected_uri"),
    [
        (False, "/source/test.dcm", "/my_custom_directory/test.dcm"),
        (
            True,
            "/output/20261105.7z!scans/image.dcm",
            "/my_custom_directory/20261105.7z!scans/image.dcm",
        ),
    ],
)
def test_write_metadata_replaces_destination_with_metadata_directory(
    monkeypatch, compress, uri, expected_uri
):
    written_dataframes = []
    monkeypatch.setattr(
        pd.DataFrame,
        "to_sql",
        lambda dataframe, *args, **kwargs: written_dataframes.append(dataframe.copy()),
    )
    config = {
        "destination": {
            "files": {
                "directory": "/output",
                "compress": compress,
                "metadata_directory": "/my_custom_directory",
            },
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        },
        "sources": {"images": {"type": "filesystem", "directory": "/source"}},
    }

    write_metadata(config, Mock(), "TestTable", pd.DataFrame({"RelativeFileArchiveURI": [uri]}))

    assert written_dataframes[0]["RelativeFileArchiveURI"].iloc[0].replace("\\", "/") == expected_uri


def test_write_metadata_replaces_source_mount_with_metadata_directory(monkeypatch):
    written_dataframes = []
    monkeypatch.setattr(
        pd.DataFrame,
        "to_sql",
        lambda dataframe, *args, **kwargs: written_dataframes.append(dataframe.copy()),
    )
    config = {
        "sources": {"images": {"type": "filesystem", "directory": "/my_images"}},
        "destination": {
            "files": {
                "directory": "/output",
                "metadata_directory": "/output_images",
            },
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        },
    }

    write_metadata(
        config,
        Mock(),
        "TestTable",
        pd.DataFrame({"RelativeFileArchiveURI": ["/my_images/subdir/instance.dcm"]}),
    )

    assert written_dataframes[0]["RelativeFileArchiveURI"].iloc[0] == (
        "/output_images/subdir/instance.dcm"
    )


def test_write_file_skips_copy_when_destination_is_none(monkeypatch):
    """write_file does not call shutil.copyfile when get_destination_location returns None."""
    mock_copyfile = Mock()
    monkeypatch.setattr("destination_writer.destination_writer.shutil.copyfile", mock_copyfile)
    monkeypatch.setattr(
        "destination_writer.destination_writer.get_destination_location",
        Mock(return_value=None),
    )
    monkeypatch.setattr("destination_writer.destination_writer.os.makedirs", Mock())

    config = {"destination": {"files": {"directory": "/dest"}}}
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": ["/src/file.dcm"]})

    write_file(config, logger, df)

    mock_copyfile.assert_not_called()
    logger.info.assert_called_once()

def test_write_metadata_skips_file_paths_when_rfau_column_absent(monkeypatch):
    """Line 27 branch: get_destination_location is not called when RFAU column is absent."""
    mock_get_dest = Mock()
    monkeypatch.setattr(
        "destination_writer.destination_writer.get_destination_location", mock_get_dest
    )
    monkeypatch.setattr(pd.DataFrame, "to_sql", lambda *a, **kw: None)

    config = {
        "destination": {
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        }
    }
    logger = Mock()
    df = pd.DataFrame({"PatientID": ["PAT001"]})

    write_metadata(config, logger, "TestTable", df)

    mock_get_dest.assert_not_called()


def test_destination_writer_does_not_call_write_file_without_rfau_column(monkeypatch):
    """destination_writer skips write_file when RelativeFileArchiveURI is not a column."""
    mock_write_file = Mock()
    monkeypatch.setattr("destination_writer.destination_writer.write_file", mock_write_file)

    config = {
        "destination": {"metadata": {"dbType": "Junk", "connectionString": "", "index": "test"}}
    }
    logger = Mock()
    df = pd.DataFrame({"PatientID": ["PAT001"]})

    destination_writer(config, logger, "SomeTable", df)

    mock_write_file.assert_not_called()


# ── get_destination_location ──────────────────────────────────────────────────

def test_get_destination_location_joins_destination_and_filename():
    import os
    row = pd.Series({"RelativeFileArchiveURI": "/some/path/to/file.dcm"})
    result = get_destination_location(row, "/dest")
    assert result == os.path.join("/dest", "file.dcm")


# ── write_file: None RFAU row ─────────────────────────────────────────────────

def test_write_file_skips_copy_when_rfau_value_is_none(monkeypatch):
    mock_copyfile = Mock()
    monkeypatch.setattr("destination_writer.destination_writer.shutil.copyfile", mock_copyfile)
    monkeypatch.setattr("destination_writer.destination_writer.os.makedirs", Mock())

    config = {"destination": {"files": {"directory": "/dest"}}}
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": [None]})

    write_file(config, logger, df)

    mock_copyfile.assert_not_called()


# ── write_file: archive URI with ! ────────────────────────────────────────────

def test_write_file_copies_archive_source_when_rfau_contains_bang(monkeypatch):
    mock_copyfile = Mock()
    mock_get_dest = Mock(return_value="/dest/archive.7z")
    monkeypatch.setattr("destination_writer.destination_writer.shutil.copyfile", mock_copyfile)
    monkeypatch.setattr("destination_writer.destination_writer.get_destination_location", mock_get_dest)
    monkeypatch.setattr("destination_writer.destination_writer.os.makedirs", Mock())

    config = {"destination": {"files": {"directory": "/dest"}}}
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": ["/src/archive.7z!file.dcm"]})

    write_file(config, logger, df)

    mock_copyfile.assert_called_once_with("/src/archive.7z", "/dest/archive.7z")


# ── write_metadata: None RFAU value in row ────────────────────────────────────

def test_write_metadata_skips_get_destination_when_rfau_value_is_none(monkeypatch):
    mock_get_dest = Mock()
    monkeypatch.setattr(
        "destination_writer.destination_writer.get_destination_location", mock_get_dest
    )
    monkeypatch.setattr(pd.DataFrame, "to_sql", lambda *a, **kw: None)

    config = {
        "destination": {
            "files": {"directory": "/dest"},
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        }
    }
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": [None]})

    write_metadata(config, logger, "TestTable", df)

    mock_get_dest.assert_not_called()


def test_write_metadata_skips_rfau_update_when_destination_location_is_none(monkeypatch):
    monkeypatch.setattr(
        "destination_writer.destination_writer.get_destination_location",
        Mock(return_value=None),
    )
    monkeypatch.setattr(pd.DataFrame, "to_sql", lambda *a, **kw: None)

    config = {
        "destination": {
            "files": {"directory": "/dest"},
            "metadata": {"dbType": "MSSQL", "connectionString": "fake", "index": "id"},
        }
    }
    logger = Mock()
    df = pd.DataFrame({"RelativeFileArchiveURI": ["/src/file.dcm"]})

    write_metadata(config, logger, "TestTable", df)

    logger.debug.assert_called()
