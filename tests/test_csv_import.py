import copy
import importlib
import os
import sys
import unittest
from io import BytesIO
from unittest.mock import patch

from oauth2client.service_account import ServiceAccountCredentials


class FakeSheet:
    def __init__(self):
        self.records = []
        self.clear_calls = 0

    def get_all_records(self):
        return copy.deepcopy(self.records)

    def clear(self):
        self.clear_calls += 1
        self.records = []

    def update(self, values):
        headers = values[0]
        self.records = [dict(zip(headers, row)) for row in values[1:]]


class CsvImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sheet = FakeSheet()
        with patch.dict(os.environ, {
            'GOOGLE_CREDENTIALS_JSON': '{}',
            'SHEET_NAME': 'Test expenses'
        }), patch.object(ServiceAccountCredentials, 'from_json_keyfile_dict', return_value=object()), \
                patch('gspread.authorize') as authorize:
            authorize.return_value.open.return_value.sheet1 = cls.sheet
            sys.modules.pop('app', None)
            cls.app_module = importlib.import_module('app')

        cls.app_module.sheet = cls.sheet
        cls.client = cls.app_module.app.test_client()

    def setUp(self):
        self.sheet.records = [{
            'id': 'existing-id',
            'description': 'Existing expense',
            'amount': 12.0,
            'category': 'Groceries',
            'date': '2026-10-01',
            'isReimbursement': False,
            'reimbursementAmount': 0.0,
            'timestamp': '2026-10-01T12:00:00'
        }]
        self.sheet.clear_calls = 0

    def test_invalid_row_rejects_entire_file_without_writing(self):
        csv_content = (
            'Date,Description,Amount (£),Category\n'
            '31/10/2026,Valid expense,£3.25,Groceries\n'
            'not-a-date,Invalid expense,£4.00,Dining\n'
        )

        response = self.client.post(
            '/api/expenses/import',
            data={'file': (BytesIO(csv_content.encode('utf-8')), 'expenses.csv')},
            content_type='multipart/form-data'
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.sheet.clear_calls, 0)
        self.assertEqual(len(self.sheet.records), 1)

    def test_valid_csv_adds_rows_and_preserves_existing_expenses(self):
        csv_content = (
            'Date,Description,Amount (£),Category\n'
            '31/10/2026,"Cafe, Glasgow",£35.96,Dining\n'
            '2026-11-01,Market,"£1,200.00",Groceries\n'
        )

        response = self.client.post(
            '/api/expenses/import',
            data={'file': (BytesIO(csv_content.encode('utf-8')), 'expenses.csv')},
            content_type='multipart/form-data'
        )

        self.assertEqual(response.status_code, 201)
        payload = response.get_json()
        self.assertEqual(payload['importedCount'], 2)
        self.assertEqual(payload['expenses'][0]['date'], '2026-10-31')
        self.assertEqual(payload['expenses'][0]['description'], 'Cafe, Glasgow')
        self.assertEqual(payload['expenses'][0]['amount'], 35.96)
        self.assertEqual(len(self.sheet.records), 3)
        self.assertEqual(self.sheet.records[-1]['id'], 'existing-id')
        self.assertEqual(self.sheet.clear_calls, 1)


if __name__ == '__main__':
    unittest.main()
