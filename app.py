import csv
import io
import math
import os
import json
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
import pandas as pd
import gspread
from oauth2client.service_account import ServiceAccountCredentials

app = Flask(__name__, static_folder='build')
CORS(app)  # Enable CORS for React frontend or dont

# -----------------------------
# Google Sheets Setup
# -----------------------------
GOOGLE_CREDENTIALS_JSON = os.environ.get("GOOGLE_CREDENTIALS_JSON")
SHEET_NAME = os.environ.get("SHEET_NAME") # e.g., "Expenses"


creds_dict = json.loads(GOOGLE_CREDENTIALS_JSON)
scope = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
credentials = ServiceAccountCredentials.from_json_keyfile_dict(creds_dict, scope)
gc = gspread.authorize(credentials)
sheet = gc.open(SHEET_NAME).sheet1

# -----------------------------
# Helper functions
# -----------------------------
def load_expenses():
    """Load expenses from Google Sheet"""
    if sheet is None:
        raise RuntimeError("Google Sheets is not connected")

    records = sheet.get_all_records()
    expenses = []
    for rec in records:
        # Handle missing fields and type conversions
        rec['isReimbursement'] = bool(rec.get('isReimbursement', False))
        rec['reimbursementAmount'] = float(rec.get('reimbursementAmount', 0)) if rec.get('reimbursementAmount') else 0.0
        rec['amount'] = float(rec.get('amount', 0))
        expenses.append(rec)
    # Sort by timestamp descending
    expenses.sort(key=lambda x: x.get('timestamp', ''), reverse=True)
    print(f"✅ Loaded {len(expenses)} expenses from Google Sheets")
    return expenses

def parse_expenses_csv(uploaded_file):
    """Validate and convert supported CSV rows to expense fields."""
    text_stream = io.TextIOWrapper(uploaded_file.stream, encoding='utf-8-sig', newline='')
    try:
        reader = csv.DictReader(text_stream, strict=True)
        if not reader.fieldnames:
            raise ValueError("The CSV file is empty or has no header row")

        headers = {}
        for header in reader.fieldnames:
            if not header or not header.strip():
                continue
            normalized_header = ' '.join(header.strip().casefold().split())
            if normalized_header in headers:
                raise ValueError(f"Duplicate CSV column: {header.strip()}")
            headers[normalized_header] = header

        date_header = headers.get('date')
        description_header = headers.get('description')
        amount_header = next(
            (headers[name] for name in ('amount (£)', 'amount', 'amount (gbp)') if name in headers),
            None
        )
        category_header = headers.get('category')
        if not all((date_header, description_header, amount_header, category_header)):
            raise ValueError("CSV must include Date, Description, Amount (£), and Category columns")

        parsed_expenses = []
        for row_number, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(f"Row {row_number} has more values than the header")
            if not any(str(value or '').strip() for value in row.values()):
                continue

            description = (row.get(description_header) or '').strip()
            amount_text = (row.get(amount_header) or '').strip().replace('£', '').replace(',', '')
            category = (row.get(category_header) or '').strip()
            date_text = (row.get(date_header) or '').strip()
            if not description or not amount_text or not category or not date_text:
                raise ValueError(f"Row {row_number} is missing a required value")

            parsed_date = None
            for date_format in ('%d/%m/%Y', '%Y-%m-%d'):
                try:
                    parsed_date = datetime.strptime(date_text, date_format)
                    break
                except ValueError:
                    continue
            if parsed_date is None:
                raise ValueError(f"Row {row_number} has an invalid date; use DD/MM/YYYY or YYYY-MM-DD")

            try:
                amount = Decimal(amount_text)
            except InvalidOperation:
                raise ValueError(f"Row {row_number} has an invalid amount")
            amount_value = float(amount)
            if not amount.is_finite() or not math.isfinite(amount_value) or amount < 0:
                raise ValueError(f"Row {row_number} has an invalid amount")

            parsed_expenses.append({
                'description': description,
                'amount': amount_value,
                'category': category,
                'date': parsed_date.strftime('%Y-%m-%d'),
                'isReimbursement': False,
                'reimbursementAmount': 0.0
            })

        if not parsed_expenses:
            raise ValueError("The CSV file contains no expense rows")
        return parsed_expenses
    finally:
        text_stream.detach()

def save_expenses(expenses):
    """Save all expenses to Google Sheet"""
    try:
        if sheet is None:
            print("Sheet not initialized")
            return False
            
        df = pd.DataFrame(expenses)
        sheet.clear()
        sheet.update([df.columns.values.tolist()] + df.values.tolist())
        print(f"✅ Saved {len(expenses)} expenses to Google Sheets")
        return True
    except Exception as e:
        print(f"❌ Error saving expenses: {e}")
        return False

# -----------------------------
# Flask routes
# -----------------------------
@app.route('/')
def serve():
    return send_from_directory(app.static_folder, 'index.html')

@app.route('/<path:path>')
def serve_static(path):
    if path.startswith('api'):
        # Let API routes be handled by their respective functions
        pass
    try:
        return send_from_directory(app.static_folder, path)
    except:
        return send_from_directory(app.static_folder, 'index.html')
@app.route('/api/health')
def health_check():
    """Health check endpoint to verify Google Sheets connection"""
    try:
        if sheet is None:
            return jsonify({'status': 'error', 'message': 'Google Sheets not connected'}), 500
        
        # Test connection by getting worksheet title
        worksheet_title = sheet.title
        return jsonify({
            'status': 'healthy', 
            'message': 'Google Sheets connected',
            'worksheet': worksheet_title
        }), 200
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500

@app.route('/api/expenses', methods=['GET'])
def get_expenses():
    try:
        expenses = load_expenses()
        return jsonify(expenses)
    except Exception as e:
        print(f"❌ Error in GET /api/expenses: {e}")
        return jsonify({'error': 'Failed to load expenses'}), 500

@app.route('/api/expenses/import', methods=['POST'])
def import_expenses():
    uploaded_file = request.files.get('file')
    if uploaded_file is None or not uploaded_file.filename:
        return jsonify({'error': 'Select a CSV file to import'}), 400
    if not uploaded_file.filename.lower().endswith('.csv'):
        return jsonify({'error': 'The uploaded file must be a CSV'}), 400

    try:
        imported_expenses = parse_expenses_csv(uploaded_file)
    except (ValueError, csv.Error, UnicodeError) as e:
        return jsonify({'error': str(e)}), 400

    try:
        timestamp = datetime.now().isoformat()
        for expense in imported_expenses:
            expense['id'] = str(uuid.uuid4())
            expense['timestamp'] = timestamp

        expenses = load_expenses()
        expenses = imported_expenses + expenses
        if not save_expenses(expenses):
            return jsonify({'error': 'Failed to save imported expenses to Google Sheets'}), 500

        return jsonify({
            'importedCount': len(imported_expenses),
            'expenses': imported_expenses
        }), 201
    except Exception as e:
        print(f"❌ Error in POST /api/expenses/import: {e}")
        return jsonify({'error': 'Failed to import expenses'}), 500

@app.route('/api/expenses', methods=['POST'])
def add_expense():
    try:
        data = request.get_json()
        required_fields = ['description', 'amount', 'category', 'date']
        for field in required_fields:
            if not data.get(field):
                return jsonify({'error': f'Missing required field: {field}'}), 400
        
        new_expense = {
            'id': str(uuid.uuid4()),
            'description': data['description'],
            'amount': float(data['amount']),
            'category': data['category'],
            'date': data['date'],
            'isReimbursement': bool(data.get('isReimbursement', False)),
            'reimbursementAmount': float(data.get('reimbursementAmount', 0)),
            'timestamp': datetime.now().isoformat()
        }
        
        expenses = load_expenses()
        expenses.insert(0, new_expense)
        if save_expenses(expenses):
            return jsonify(new_expense), 201
        else:
            return jsonify({'error': 'Failed to save expense'}), 500
    except Exception as e:
        print(f"❌ Error in POST /api/expenses: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/expenses/<expense_id>', methods=['DELETE'])
def delete_expense(expense_id):
    try:
        expenses = load_expenses()
        expenses = [exp for exp in expenses if exp['id'] != expense_id]
        if save_expenses(expenses):
            return jsonify({'message': 'Expense deleted successfully'}), 200
        else:
            return jsonify({'error': 'Failed to delete expense'}), 500
    except Exception as e:
        print(f"❌ Error in DELETE /api/expenses: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/expenses/<expense_id>', methods=['PUT'])
def update_expense(expense_id):
    try:
        data = request.get_json()
        required_fields = ['description', 'amount', 'category', 'date']
        for field in required_fields:
            if not data.get(field):
                return jsonify({'error': f'Missing required field: {field}'}), 400
        
        expenses = load_expenses()
        expense_found = False
        
        for expense in expenses:
            if expense['id'] == expense_id:
                expense.update({
                    'description': data['description'],
                    'amount': float(data['amount']),
                    'category': data['category'],
                    'date': data['date'],
                    'isReimbursement': bool(data.get('isReimbursement', False)),
                    'reimbursementAmount': float(data.get('reimbursementAmount', 0)),
                    'timestamp': datetime.now().isoformat()  # Update timestamp
                })
                expense_found = True
                break
        
        if not expense_found:
            return jsonify({'error': 'Expense not found'}), 404
            
        if save_expenses(expenses):
            return jsonify({'message': 'Expense updated successfully'}), 200
        else:
            return jsonify({'error': 'Failed to update expense'}), 500
    except Exception as e:
        print(f"❌ Error in PUT /api/expenses: {e}")
        return jsonify({'error': str(e)}), 500
    

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)