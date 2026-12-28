import streamlit as st
import pandas as pd
import pdfplumber
import plotly.express as px
import io
import json
import os
import re

st.set_page_config(page_title="Bank Statement Analyzer", layout="wide")

# --- Visitor & Analysis Counter Setup ---
STATS_FILE = "usage_stats.json"
START_COUNT = 5001

def load_stats():
    if os.path.exists(STATS_FILE):
        try:
            with open(STATS_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"visitors": START_COUNT, "analyses": START_COUNT}

def save_stats(stats):
    try:
        with open(STATS_FILE, "w") as f:
            json.dump(stats, f)
    except Exception:
        pass

stats = load_stats()

if "visited" not in st.session_state:
    stats["visitors"] += 1
    save_stats(stats)
    st.session_state["visited"] = True

if "last_counted_file" not in st.session_state:
    st.session_state["last_counted_file"] = None

# --- Smart Helper Functions ---

def clean_header(text):
    """Removes line breaks and extra spaces from table headers."""
    if not text:
        return ""
    return re.sub(r'\s+', ' ', str(text).replace('\n', ' ')).strip().lower()

def clean_number(val):
    """Extracts a clean float from strings like '1,252.36 Cr' or '300.00 D'."""
    if val is None or pd.isna(val):
        return 0.0
    s = str(val).replace(',', '').strip()
    # Remove Cr / Dr / C / D / ₹ / Rs suffixes or prefixes
    s = re.sub(r'(?i)\b(cr|dr|inr|rs\.?)\b', '', s)
    s = re.sub(r'(?i)\s+[cd]$', '', s)
    s = s.replace('₹', '').strip()
    match = re.search(r'-?\d+(\.\d+)?', s)
    return float(match.group()) if match else 0.0

def is_header_row(row):
    """Checks if a table row is a valid bank/credit card transaction header."""
    cleaned = [clean_header(cell) for cell in row if cell]
    joined = " ".join(cleaned)
    has_date = any('date' in c for c in cleaned)
    has_txn_col = any(
        k in joined for k in [
            'debit', 'credit', 'withdrawal', 'deposit',
            'particulars', 'narration', 'transaction details', 'amount'
        ]
    )
    # Exclude non-transaction tables like PPF Account Details or Schedule of Charges
    is_junk = any(k in joined for k in ['maturity date', 'annual fee', 'nominee', 'relationship type'])
    return has_date and has_txn_col and not is_junk

def expand_multiline_row(row):
    """Splits SBI Credit Card rows where 2+ dates/amounts are merged in one cell."""
    if not row or not row[0]:
        return [row]
    date_lines = [line.strip() for line in str(row[0]).split('\n') if line.strip()]
    if len(date_lines) <= 1:
        return [row]
    # Check if every line in column 0 looks like a date
    date_pattern = re.compile(r'^\d{1,2}[-/\s][A-Za-z0-9]{2,3}[-/\s]\d{2,4}$')
    if all(date_pattern.match(d) for d in date_lines):
        expanded = []
        split_cols = [[l.strip() for l in str(c or '').split('\n') if l.strip()] for c in row]
        for i in range(len(date_lines)):
            new_row = [col[i] if i < len(col) else "" for col in split_cols]
            expanded.append(new_row)
        return expanded
    return [row]

def parse_pdf(file):
    """Universal PDF parser for Indian Bank & Credit Card statements."""
    extracted_frames = []
    last_valid_headers = None

    with pdfplumber.open(file) as pdf:
        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                if not table:
                    continue

                header_idx = None
                for idx, row in enumerate(table):
                    if is_header_row(row):
                        header_idx = idx
                        break

                if header_idx is not None:
                    headers = [clean_header(h) for h in table[header_idx]]
                    last_valid_headers = headers
                    data_rows = table[header_idx + 1:]
                elif last_valid_headers is not None and len(table[0]) == len(last_valid_headers):
                    # Continuation of the previous page's table
                    headers = last_valid_headers
                    data_rows = table
                else:
                    continue

                # Expand any merged multi-line rows (e.g., SBI Credit Card)
                clean_rows = []
                for r in data_rows:
                    if not any(r):
                        continue
                    for sub_row in expand_multiline_row(r):
                        # Match row length to header length
                        if len(sub_row) < len(headers):
                            sub_row = sub_row + [""] * (len(headers) - len(sub_row))
                        clean_rows.append(sub_row[:len(headers)])

                if clean_rows:
                    df_part = pd.DataFrame(clean_rows, columns=headers)
                    extracted_frames.append(standardize_dataframe(df_part))

    if extracted_frames:
        combined = pd.concat(extracted_frames, ignore_index=True)
        return combined
    return pd.DataFrame()

def find_excel_header(df):
    """Finds the actual transaction header row inside Excel/CSV files."""
    if is_header_row(df.columns.tolist()):
        return df
    for idx in range(min(25, len(df))):
        row_vals = df.iloc[idx].tolist()
        if is_header_row(row_vals):
            new_df = df.iloc[idx + 1:].copy()
            new_df.columns = [clean_header(c) for c in row_vals]
            return new_df
    df.columns = [clean_header(c) for c in df.columns]
    return df

def standardize_dataframe(df):
    """Maps varying Indian bank & credit card headers to a unified schema."""
    df = df.copy()
    df.columns = [clean_header(c) for c in df.columns]

    # Map columns flexibly using partial keyword matching
    col_map = {}
    for col in df.columns:
        if 'date' in col and 'Date' not in col_map.values():
            col_map[col] = 'Date'
        elif any(k in col for k in ['particular', 'narration', 'transaction detail', 'description', 'remark']) and 'Description' not in col_map.values():
            col_map[col] = 'Description'
        elif any(k in col for k in ['cheque', 'chq', 'ref', 'refer']) and 'Ref/Cheque No' not in col_map.values():
            col_map[col] = 'Ref/Cheque No'
        elif any(k in col for k in ['withdrawal', 'debit', 'dr']) and 'balance' not in col and 'Debit' not in col_map.values():
            col_map[col] = 'Debit'
        elif any(k in col for k in ['deposit', 'credit', 'cr']) and 'balance' not in col and 'Credit' not in col_map.values():
            col_map[col] = 'Credit'
        elif 'balance' in col and 'Balance' not in col_map.values():
            col_map[col] = 'Balance'
        elif 'amount' in col and 'Amount' not in col_map.values():
            col_map[col] = 'Amount'

    df = df.rename(columns=col_map)

    # Handle Credit Card statements with a single 'Amount' column (e.g., '300.00 C' or '1,400.00 D')
    if 'Amount' in df.columns and 'Debit' not in df.columns and 'Credit' not in df.columns:
        def split_credit(val):
            s = str(val).strip().upper()
            return clean_number(s) if (s.endswith('C') or s.endswith('CR')) else 0.0

        def split_debit(val):
            s = str(val).strip().upper()
            return clean_number(s) if not (s.endswith('C') or s.endswith('CR')) else 0.0

        df['Credit'] = df['Amount'].apply(split_credit)
        df['Debit'] = df['Amount'].apply(split_debit)

    required_cols = ['Date', 'Description', 'Ref/Cheque No', 'Debit', 'Credit', 'Balance']
    for col in required_cols:
        if col not in df.columns:
            df[col] = 0.0 if col in ['Debit', 'Credit', 'Balance'] else ""

    df = df[required_cols].copy()

    # Clean Description text
    df['Description'] = df['Description'].astype(str).str.replace('\n', ' ', regex=False).str.strip()
    df['Ref/Cheque No'] = df['Ref/Cheque No'].astype(str).str.replace('\n', ' ', regex=False).str.strip()

    # Extract UPI / NEFT / RTGS reference numbers from Description if Ref column is empty
    def extract_ref(row):
        if row['Ref/Cheque No'] and row['Ref/Cheque No'].lower() not in ['nan', 'none', '']:
            return row['Ref/Cheque No']
        match = re.search(r'(?:UPI/|NEFT[-/]|RTGS[-/]|IMPS[-/])(\w+)', row['Description'], re.IGNORECASE)
        return match.group(1) if match else ""

    df['Ref/Cheque No'] = df.apply(extract_ref, axis=1)

    # Clean numbers
    for col in ['Debit', 'Credit', 'Balance']:
        if df[col].dtype == object:
            df[col] = df[col].apply(clean_number)
        else:
            df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0.0)

    # Parse Dates (handles DD/MM/YYYY, DD-MM-YYYY, and DD Mon YY like '26 Nov 26')
    df['Date'] = pd.to_datetime(df['Date'].astype(str).str.strip(), dayfirst=True, errors='coerce')
    df = df.dropna(subset=['Date'])

    # Remove Opening/Closing Balance summary rows so they don't clutter transactions
    df = df[~df['Description'].str.lower().isin(['opening balance', 'closing balance'])]

    return df

def convert_df_to_excel(df):
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Statement Analysis')
    return output.getvalue()

# --- Main App UI ---
st.title("🏦 Bank Statement Analyzer")

meter_col1, meter_col2, meter_col3 = st.columns([1, 1, 2])
meter_col1.metric("👥 Total Visitors / Users", f"{stats['visitors']:,}")
meter_col2.metric("📈 Statements Analyzed", f"{stats['analyses']:,}")

st.markdown("---")

uploaded_file = st.file_uploader("Upload Bank or Credit Card Statement (PDF, CSV, Excel)", type=["pdf", "csv", "xlsx", "xls"])

if uploaded_file:
    try:
        file_extension = uploaded_file.name.split('.')[-1].lower()
        if file_extension == 'pdf':
            df = parse_pdf(uploaded_file)
        elif file_extension == 'csv':
            raw_df = pd.read_csv(uploaded_file)
            df = standardize_dataframe(find_excel_header(raw_df))
        else:
            raw_df = pd.read_excel(uploaded_file)
            df = standardize_dataframe(find_excel_header(raw_df))

        if df.empty:
            st.error("Could not extract transactions. If the PDF is password-protected or scanned as an image, please unlock it or upload the Excel/CSV version.")
            st.stop()

        # Increment analysis meter once per newly uploaded file
        file_id = f"{uploaded_file.name}_{uploaded_file.size}"
        if st.session_state["last_counted_file"] != file_id:
            stats["analyses"] += 1
            save_stats(stats)
            st.session_state["last_counted_file"] = file_id
            st.rerun()

        # --- Sidebar Filters & Sorting ---
        st.sidebar.header("🔍 Filter Transactions")

        min_date, max_date = df['Date'].min(), df['Date'].max()
        start_date = st.sidebar.date_input("Start Date", min_date)
        end_date = st.sidebar.date_input("End Date", max_date)

        desc_search = st.sidebar.text_input("Search Description (e.g., UPI, Hospital, PPF)")
        ref_search = st.sidebar.text_input("Search Ref/Cheque/NEFT/RTGS No.")

        st.sidebar.markdown("**Amount Filters**")
        min_debit = st.sidebar.number_input("Minimum Debit (₹)", value=0.0)
        min_credit = st.sidebar.number_input("Minimum Credit (₹)", value=0.0)

        st.sidebar.header("↕️ Sort Data")
        sort_column = st.sidebar.selectbox("Sort By", ['Date', 'Debit', 'Credit', 'Balance'])
        sort_order = st.sidebar.radio("Order", ['Ascending', 'Descending'])

        # --- Apply Filters ---
        mask = (df['Date'].dt.date >= start_date) & (df['Date'].dt.date <= end_date)

        if desc_search:
            mask = mask & df['Description'].astype(str).str.contains(desc_search, case=False, na=False)
        if ref_search:
            mask = mask & df['Ref/Cheque No'].astype(str).str.contains(ref_search, case=False, na=False)
        if min_debit > 0:
            mask = mask & (df['Debit'] >= min_debit)
        if min_credit > 0:
            mask = mask & (df['Credit'] >= min_credit)

        filtered_df = df.loc[mask]

        ascending_bool = True if sort_order == 'Ascending' else False
        filtered_df = filtered_df.sort_values(by=sort_column, ascending=ascending_bool)

        # --- Dashboard Metrics ---
        st.subheader("📊 Financial Overview (Filtered)")
        total_inflow = filtered_df['Credit'].sum()
        total_outflow = filtered_df['Debit'].sum()
        net_flow = total_inflow - total_outflow

        col1, col2, col3 = st.columns(3)
        col1.metric("Total Inflow (Credits)", f"₹ {total_inflow:,.2f}")
        col2.metric("Total Outflow (Debits)", f"₹ {total_outflow:,.2f}")
        col3.metric("Net Flow", f"₹ {net_flow:,.2f}")

        # --- Charts ---
        if total_inflow > 0 or total_outflow > 0:
            chart_data = pd.DataFrame({
                "Category": ["Inflow (Credit)", "Outflow (Debit)"],
                "Amount": [total_inflow, total_outflow]
            })
            fig = px.bar(chart_data, x="Category", y="Amount", color="Category",
                         color_discrete_sequence=["#2ecc71", "#e74c3c"],
                         title="Inflow vs Outflow")
            st.plotly_chart(fig, use_container_width=True)

        # --- Data Table & Export ---
        st.subheader("📑 Transaction Details")
        st.dataframe(filtered_df, use_container_width=True)

        st.markdown("### 📥 Download & Print")
        dl_col1, dl_col2, dl_col3 = st.columns([1, 1, 2])

        csv = filtered_df.to_csv(index=False).encode('utf-8')
        dl_col1.download_button(label="⬇️ Download CSV", data=csv, file_name="statement_analysis.csv", mime="text/csv")

        excel_data = convert_df_to_excel(filtered_df)
        dl_col2.download_button(label="⬇️ Download Excel", data=excel_data, file_name="statement_analysis.xlsx", mime="application/vnd.ms-excel")

        st.info("🖨️ **To Save as PDF or Print:** Press `Ctrl + P` (or `Cmd + P` on Mac) on your keyboard to print this entire dashboard view, and select 'Save as PDF' as your printer.")

    except Exception as e:
        st.error(f"An error occurred while processing the file: {str(e)}")

# --- Custom Footer ---
st.markdown("---")
st.markdown(
    """
    <div style='text-align: center; color: #888888; font-size: 14px;'>
        Created and Copyright © by Dr. Rahul Patil, Asst. Prof. Dept. of Zoology, PDEA's Annasaheb Waghire College, Otur, Junnar, Pune.
    </div>
    """,
    unsafe_allow_html=True
)
