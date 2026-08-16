#!/usr/bin/env python3
"""Backup regressions for the app-managed workbook identity files."""

import json
import hashlib
import io
import os
import pathlib
import sqlite3
import sys
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import backup


class SheetStateBackupTests(unittest.TestCase):
    def test_valid_private_state_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / ".network21-sheet.json"
            path.write_text(json.dumps({
                "sheet_id": "sheet-1", "folder_id": "folder-1",
            }), encoding="utf-8")
            os.chmod(path, 0o600)
            value = backup.validate_sheet_state(
                str(path), ("sheet_id", "folder_id"))
            self.assertEqual(value["sheet_id"], "sheet-1")

    def test_state_must_be_private_and_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / ".operations-master-sheet.json"
            path.write_text("{}", encoding="utf-8")
            os.chmod(path, 0o644)
            with self.assertRaisesRegex(RuntimeError, "mode 0600"):
                backup.validate_sheet_state(str(path), ("sheet_id",))
            os.chmod(path, 0o600)
            with self.assertRaisesRegex(RuntimeError, "workbook identity"):
                backup.validate_sheet_state(str(path), ("sheet_id",))


class ShippingLabelBackupTests(unittest.TestCase):
    @staticmethod
    def _database(label_data, *, path="12/shipping-labels/N21-000001-token.pdf",
                  stored_hash=None):
        connection = sqlite3.connect(":memory:")
        connection.execute(
            "CREATE TABLE outbound_parcels ("
            "id INTEGER PRIMARY KEY, label_local_path TEXT, "
            "label_size_bytes INTEGER, label_sha256 TEXT)"
        )
        connection.execute(
            "INSERT INTO outbound_parcels VALUES (1, ?, ?, ?)",
            (path, len(label_data), stored_hash or hashlib.sha256(
                label_data).hexdigest()),
        )
        return connection

    @staticmethod
    def _archive(label_data, *, include=True,
                 path="12/shipping-labels/N21-000001-token.pdf"):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            if include:
                member = tarfile.TarInfo("order-photos/" + path)
                member.size = len(label_data)
                archive.addfile(member, io.BytesIO(label_data))
        buffer.seek(0)
        archive = tarfile.open(fileobj=buffer, mode="r")
        return buffer, archive, {member.name: member for member in archive}

    def test_archived_label_matches_database_metadata(self):
        label = b"%PDF-1.4\nshipping label\n%%EOF\n"
        connection = self._database(label)
        buffer, archive, members = self._archive(label)
        try:
            self.assertEqual(
                backup.validate_archived_shipping_labels(
                    connection, members, archive),
                1,
            )
        finally:
            archive.close()
            buffer.close()
            connection.close()

    def test_archived_label_must_exist(self):
        label = b"%PDF-1.4\nshipping label\n%%EOF\n"
        connection = self._database(label)
        buffer, archive, members = self._archive(label, include=False)
        try:
            with self.assertRaisesRegex(RuntimeError, "missing outbound parcel"):
                backup.validate_archived_shipping_labels(
                    connection, members, archive)
        finally:
            archive.close()
            buffer.close()
            connection.close()

    def test_archived_label_hash_must_match(self):
        label = b"%PDF-1.4\nshipping label\n%%EOF\n"
        connection = self._database(label, stored_hash="0" * 64)
        buffer, archive, members = self._archive(label)
        try:
            with self.assertRaisesRegex(RuntimeError, "failed verification"):
                backup.validate_archived_shipping_labels(
                    connection, members, archive)
        finally:
            archive.close()
            buffer.close()
            connection.close()


if __name__ == "__main__":
    unittest.main()
