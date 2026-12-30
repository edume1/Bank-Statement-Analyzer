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

# --- Category Classification Engine ---
CATEGORY_RULES = [
    ("Medical & Health", [
        "hospital", "diagnostic", "pharma", "medical", "clinic", "lab", "doctor", "health"
    ]),
    ("Food & Dining", [
        "zomato", "swiggy", "hotel", "restaurant", "rerant", "thali", "misal", "cafe", "bakery", "bhoj"
    ]),
    ("Fuel & Travel", [
        "petrol", "fuel", "cng", "hpcl", "bpcl", "iocl", "parking", "irctc", "uber", "ola", "toll", "fastag", "auto"
    ]),
    ("Insurance, Loan & EMI", [
        "ach", "maxlife", "lic", "insurance", "loan", "recovery", "emi", "bajaj", "cred"
    ]),
    ("Savings & Investments", [
        "ppf", "sip", "mutual", "zerodha", "groww", "int.pd", "interest", "rd", "fd", "dividend"
    ]),
    ("Bills & Utilities", [
        "electricity", "mseb", "broadband", "jio", "airtel", "recharge", "bill", "gas", "water", "dth"
    ]),
    ("Cash & Cheque", [
        "atm", "self", "cheque", "chq", "cash"
    ]),
    ("Shopping & Retail", [
        "amazon", "flipkart", "mart", "enterprises", "enterpr", "digital", "store", "shop", "techno"
    ]),
    ("Transfers & Salary", [
        "neft", "rtgs", "imps", "salary", "by transfer", "gift", "payment received"
    ]),
    ("UPI Payments", [
        "upi", "paytm", "one97", "gpay", "phonepe", "bharatpe"
    ]),
]

def categorize_transaction(desc):
    text = str(desc).lower()
    for category, keywords in CATEGORY_RULES:
        if any(k in text for k in keywords):
            return category
    return "Other"

# --- Date & Number Parsing Helpers ---
DATE_REGEX = re.compile(
    r'\b(\d{2}[/-]\d{2}[/-]\d{2,4}|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{2,4})\b',
    re.IGNORECASE
)

AMOUNT_RE = re.compile(
    r'(?<![\d/.-])(\d{1,3}(?:,\d{2,3})*\.\d{2}|\d+\.\d{2})(?:\s*(Cr|Dr|C|D)\b)?',
    re.IGNORECASE
)

IGNORE_LINE_KEYWORDS = [
    'page ', 'statement for account', 'all the amounts', 'end of statement',
    'cyber crime', 'customer care', 'pay digitally', 'www.', 'https://',
    'abbreviations', 'nominee details', 'important messages', 'schedule of charges',
    'total transaction count', 'total debit', 'total credit', 'system generated',
    'unless a constituent', 'base branch address', 'date of birth', 'account open date',
    'statement date', 'payment due date', 'maturity date', 'credit limit', 'available credit',
    'total amount due', 'minimum amount due', 'previous balance', 'finance charge',
    'statement period', 'account summary'
]

def parse_single_date(val):
    if pd.isna(val):
        return pd.NaT
    s = str(val).strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%d %b %Y", "%d %b %y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return pd.to_datetime(s, format=fmt)
        except Exception:
            continue
    return pd.to_datetime(s, dayfirst=True, errors="coerce")

def clean_header(text):
    if not text:
        return ""
    return re.sub(r'\s+', ' ', str(text).replace('\n', ' ')).strip().lower()

def clean_number(val):
    if val is None or pd.isna(val):
        return 0.0
    s = str(val).replace(',', '').strip()
    s = re.sub(r'(?i)\b(cr|dr|inr|rs\.?)\b', '', s)
    s = re.sub(r'(?i)\s+[cd]$', '', s)
    s = s.replace('₹', '').strip()
    match = re.search(r'-?\d+(\.\d+)?', s)
    return float(match.group()) if match else 0.0

def extract_ref_from_text(text):
    if not text:
        return ""
    m = re.search(r'(?:UPI[/\s]|NEFT[-/\s]|RTGS[-/\s]|IMPS[-/\s])([A-Za-z0-9]{6,20})', text, re.IGNORECASE)
    if m:
        return m.group(1)
    m2 = re.search(r'\b(\d{12}|\d{6})\b', text)
    if m2:
        return m2.group(1)
    return ""

# --- Smart Text PDF Parser (Fixed for Wide Lines & Wrapped Dates) ---
def parse_pdf_smart(file, password=""):
    file.seek(0)
    raw_lines = []
    skipped_lines = []

    with pdfplumber.open(file, password=password) as pdf:
        for page in pdf.pages:
            text = page.extract_text(x_tolerance=2, y_tolerance=3)
            if not text:
                text = page.extract_text()
            if text:
                raw_lines.extend(text.split('\n'))

    # Pass 1: Find Opening Balance anywhere in the PDF
    global_opening_balance = None
    for line in raw_lines:
        if 'opening balance' in line.lower():
            amts = AMOUNT_RE.findall(line)
            if amts:
                global_opening_balance = float(amts[-1][0].replace(',', ''))
                break

    # Pass 2: Group lines into transaction blocks
    blocks = []
    current_block = None

    for line in raw_lines:
        # Collapse extra spaces so line length is always accurate
        stripped = re.sub(r'\s+', ' ', line).strip()
        if not stripped:
            continue
        lower_line = stripped.lower()

        if any(k in lower_line for k in IGNORE_LINE_KEYWORDS):
            continue

        # Capture section-level Opening Balance (e.g., BoB Savings vs PPF)
        if 'opening balance' in lower_line:
            amts = AMOUNT_RE.findall(stripped)
            if amts:
                if current_block:
                    blocks.append(current_block)
                    current_block = None
                blocks.append({
                    "is_opening": True,
                    "opening_bal": float(amts[-1][0].replace(',', ''))
                })
            continue

        if 'closing balance' in lower_line:
            if current_block:
                blocks.append(current_block)
                current_block = None
            continue

        date_match = DATE_REGEX.search(stripped[:22])
        is_new_date = date_match is not None and date_match.start() <= 6

        # Protect against wrapped dates inside narrations (e.g. "to 31-10-2026")
        if is_new_date and current_block is not None:
            prev_has_amount = bool(AMOUNT_RE.search(current_block["rest_text"]))
            rest_after_date = stripped[date_match.end():].strip()
            if not prev_has_amount and not rest_after_date:
                # Just a lone wrapped date — append to current block instead of splitting
                current_block["rest_text"] += " " + stripped
                continue

        if is_new_date:
            if current_block:
                blocks.append(current_block)
            current_block = {
                "is_opening": False,
                "date_str": date_match.group(1).strip(),
                "rest_text": stripped[date_match.end():].strip(),
                "raw_line": stripped
            }
        elif current_block is not None:
            if not re.match(r'^(date|particulars|narration|sr\.?no|txn date)', lower_line):
                current_block["rest_text"] += " " + stripped

    if current_block:
        blocks.append(current_block)

    # Extract amounts and descriptions
    parsed_rows = []
    for b in blocks:
        if b.get("is_opening"):
            parsed_rows.append(b)
            continue

        amounts_found = AMOUNT_RE.findall(b["rest_text"])
        if not amounts_found:
            skipped_lines.append(b.get("raw_line", b["date_str"] + " " + b["rest_text"]))
            continue

        desc = AMOUNT_RE.sub(' ', b["rest_text"])
        desc = re.sub(r'\s+', ' ', desc).strip()
        ref_no = extract_ref_from_text(b["rest_text"])

        parsed_rows.append({
            "is_opening": False,
            "date_str": b["date_str"],
            "desc": desc,
            "ref": ref_no,
            "amounts": [(float(a[0].replace(',', '')), a[1].upper()) for a in amounts_found]
        })

    # Pass 3: Resolve Debit, Credit, and Balance
    final_records = []
    prev_bal = global_opening_balance

    for i, row in enumerate(parsed_rows):
        if row.get("is_opening"):
            prev_bal = row["opening_bal"]
            continue

        amts = row["amounts"]
        debit, credit, bal = 0.0, 0.0, 0.0

        if len(amts) == 1:
            val, tag = amts[0]
            if tag in ['C', 'CR']:
                credit = val
            else:
                debit = val
            bal = 0.0
        else:
            a_val, _ = amts[-2]
            b_val, _ = amts[-1]
            matched = False

            if prev_bal is not None:
                if abs((prev_bal - a_val) - b_val) < 0.05:
                    debit, bal, matched = a_val, b_val, True
                elif abs((prev_bal + a_val) - b_val) < 0.05:
                    credit, bal, matched = a_val, b_val, True
                elif abs((prev_bal - b_val) - a_val) < 0.05:
                    debit, bal, matched = b_val, a_val, True
                elif abs((prev_bal + b_val) - a_val) < 0.05:
                    credit, bal, matched = b_val, a_val, True

            if not matched:
                bal, amt = b_val, a_val
                if i + 1 < len(parsed_rows) and not parsed_rows[i + 1].get("is_opening"):
                    next_amts = parsed_rows[i + 1]["amounts"]
                    if len(next_amts) >= 2:
                        na, nb = next_amts[-2][0], next_amts[-1][0]
                        if abs((a_val - na) - nb) < 0.05 or abs((a_val + na) - nb) < 0.05:
                            bal, amt = a_val, b_val

                credit_words = ['deposit', 'credit', 'int.pd', 'by transfer', 'refund', 'gift', 'salary', 'reversal']
                if any(k in row["desc"].lower() for k in credit_words):
                    credit = amt
                else:
                    debit = amt

            prev_bal = bal

        final_records.append({
            "Date": parse_single_date(row["date_str"]),
            "Description": row["desc"],
            "Category": categorize_transaction(row["desc"]),
            "Ref/Cheque No": row["ref"],
            "Debit": debit,
            "Credit": credit,
            "Balance": bal
        })

    if not final_records:
        return pd.DataFrame(), skipped_lines

    df = pd.DataFrame(final_records)
    df = df.dropna(subset=['Date'])
    return df, skipped_lines

# --- Table-Mode PDF Fallback Parser ---
def parse_pdf_tables(file, password=""):
    file.seek(0)
    frames = []
    last_headers = None
    with pdfplumber.open(file, password=password) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                if not table:
                    continue
                h_idx = None
                for idx, row in enumerate(table):
                    if is_header_row(row):
                        h_idx = idx
                        break
                if h_idx is not None:
                    headers = [clean_header(c) for c in table[h_idx]]
                    last_headers = headers
                    rows = table[h_idx + 1:]
                elif last_headers and len(table[0]) == len(last_headers):
                    headers = last_headers
                    rows = table
                else:
                    continue
                clean_rows = [r[:len(headers)] + [""] * max(0, len(headers) - len(r)) for r in rows if any(r)]
                if clean_rows:
                    frames.append(standardize_excel_df(pd.DataFrame(clean_rows, columns=headers)))
    if frames:
        return pd.concat(frames, ignore_index=True), []
    return pd.DataFrame(), []

# --- Excel / CSV Helpers ---
def is_header_row(row):
    cleaned = [clean_header(cell) for cell in row if cell]
    joined = " ".join(cleaned)
    has_date = any('date' in c for c in cleaned)
    has_txn_col = any(
        k in joined for k in [
            'debit', 'credit', 'withdrawal', 'deposit',
            'particulars', 'narration', 'transaction details', 'amount'
        ]
    )
    return has_date and has_txn_col

def find_excel_header(df):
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

def standardize_excel_df(df):
    df = df.copy()
    df.columns = [clean_header(c) for c in df.columns]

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

    df = df.rename(columns=col_map)
    required_cols = ['Date', 'Description', 'Ref/Cheque No', 'Debit', 'Credit', 'Balance']
    for col in required_cols:
        if col not in df.columns:
            df[col] = 0.0 if col in ['Debit', 'Credit', 'Balance'] else ""

    df = df[required_cols].copy()
    df['Description'] = df['Description'].astype(str).str.replace('\n', ' ', regex=False).str.strip()
    df['Ref/Cheque No'] = df['Ref/Cheque No'].astype(str).str.replace('\n', ' ', regex=False).str.strip()
    df['Category'] = df['Description'].apply(categorize_transaction)

    for col in ['Debit', 'Credit', 'Balance']:
        df[col] = df[col].apply(clean_number)

    df['Date'] = df['Date'].apply(parse_single_date)
    df = df.dropna(subset=['Date'])
    df = df[~df['Description'].str.lower().isin(['opening balance', 'closing balance'])]
    return df[['Date', 'Description', 'Category', 'Ref/Cheque No', 'Debit', 'Credit', 'Balance']]

def convert_df_to_excel(df):
    output = io.BytesIO()
    export_df = df.copy()
    export_df['Date'] = export_df['Date'].dt.strftime('%d-%m-%Y')
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        export_df.to_excel(writer, index=False, sheet_name='Statement Analysis')
    return output.getvalue()

# --- Main App UI ---
st.title("🏦 Bank Statement Analyzer")

meter_col1, meter_col2, meter_col3 = st.columns([1, 1, 2])
meter_col1.metric("👥 Total Visitors / Users", f"{stats['visitors']:,}")
meter_col2.metric("📈 Statements Analyzed", f"{stats['analyses']:,}")

st.markdown("---")

uploaded_file = st.file_uploader("Upload Bank or Credit Card Statement (PDF, CSV, Excel)", type=["pdf", "csv", "xlsx", "xls"])

pdf_password = ""
pdf_mode = "Smart Text Mode (Recommended)"
if uploaded_file and uploaded_file.name.lower().endswith(".pdf"):
    opt_col1, opt_col2 = st.columns([2, 1])
    with opt_col1:
        pdf_password = st.text_input(
            "🔒 PDF Password (leave blank if not locked)",
            type="password",
            placeholder="Enter password and press Enter..."
        )
    with opt_col2:
        pdf_mode = st.selectbox("⚙️ PDF Reader Mode", ["Smart Text Mode (Recommended)", "Grid Table Mode"])

if uploaded_file:
    try:
        skipped_lines = []
        file_extension = uploaded_file.name.split('.')[-1].lower()
        if file_extension == 'pdf':
            if pdf_mode == "Smart Text Mode (Recommended)":
                df, skipped_lines = parse_pdf_smart(uploaded_file, password=pdf_password)
            else:
                df, skipped_lines = parse_pdf_tables(uploaded_file, password=pdf_password)
        elif file_extension == 'csv':
            raw_df = pd.read_csv(uploaded_file)
            df = standardize_excel_df(find_excel_header(raw_df))
        else:
            raw_df = pd.read_excel(uploaded_file)
            df = standardize_excel_df(find_excel_header(raw_df))

        if df.empty:
            st.error("Could not extract transactions. Try switching 'PDF Reader Mode' above, or upload the Excel/CSV version from your bank portal.")
            st.stop()

        file_id = f"{uploaded_file.name}_{uploaded_file.size}"
        if st.session_state["last_counted_file"] != file_id:
            stats["analyses"] += 1
            save_stats(stats)
            st.session_state["last_counted_file"] = file_id
            st.rerun()

        # --- Sidebar Filters & Sorting ---
        st.sidebar.header("🔍 Filter Transactions")

        min_date, max_date = df['Date'].min().date(), df['Date'].max().date()
        start_date = st.sidebar.date_input("Start Date", min_date)
        end_date = st.sidebar.date_input("End Date", max_date)

        all_categories = sorted(df['Category'].unique().tolist())
        selected_categories = st.sidebar.multiselect("Filter by Category", all_categories, default=all_categories)

        desc_search = st.sidebar.text_input("Search Description (e.g., UPI, Hospital, PPF)")
        ref_search = st.sidebar.text_input("Search Ref/Cheque/NEFT/RTGS No.")

        st.sidebar.markdown("**Amount Filters**")
        min_debit = st.sidebar.number_input("Minimum Debit (₹)", value=0.0)
        min_credit = st.sidebar.number_input("Minimum Credit (₹)", value=0.0)

        st.sidebar.header("↕️ Sort Data")
        sort_column = st.sidebar.selectbox("Sort By", ['Date', 'Debit', 'Credit', 'Balance', 'Category'])
        sort_order = st.sidebar.radio("Order", ['Ascending', 'Descending'])

        # --- Apply Filters ---
        mask = (
            (df['Date'].dt.date >= start_date) &
            (df['Date'].dt.date <= end_date) &
            (df['Category'].isin(selected_categories))
        )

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
        st.subheader(f"📊 Financial Overview ({len(filtered_df)} Transactions)")
        total_inflow = filtered_df['Credit'].sum()
        total_outflow = filtered_df['Debit'].sum()
        net_flow = total_inflow - total_outflow

        col1, col2, col3 = st.columns(3)
        col1.metric("Total Inflow (Credits)", f"₹ {total_inflow:,.2f}")
        col2.metric("Total Outflow (Debits)", f"₹ {total_outflow:,.2f}")
        col3.metric("Net Flow", f"₹ {net_flow:,.2f}")

        # --- Charts ---
        chart_col1, chart_col2 = st.columns(2)

        with chart_col1:
            if total_inflow > 0 or total_outflow > 0:
                chart_data = pd.DataFrame({
                    "Category": ["Inflow (Credit)", "Outflow (Debit)"],
                    "Amount": [total_inflow, total_outflow]
                })
                fig_bar = px.bar(
                    chart_data, x="Category", y="Amount", color="Category",
                    color_discrete_sequence=["#2ecc71", "#e74c3c"],
                    title="Inflow vs Outflow"
                )
                st.plotly_chart(fig_bar, use_container_width=True)

        with chart_col2:
            cat_spend = filtered_df.groupby("Category", as_index=False)["Debit"].sum()
            cat_spend = cat_spend[cat_spend["Debit"] > 0]
            if not cat_spend.empty:
                fig_pie = px.pie(
                    cat_spend, names="Category", values="Debit",
                    title="Spending Breakdown by Category (Debits)",
                    hole=0.35
                )
                st.plotly_chart(fig_pie, use_container_width=True)

        # --- Category Summary Table ---
        st.subheader("📂 Category-Wise Summary")
        cat_summary = filtered_df.groupby("Category", as_index=False).agg(
            Transactions=("Date", "count"),
            Total_Debit=("Debit", "sum"),
            Total_Credit=("Credit", "sum")
        ).sort_values(by="Total_Debit", ascending=False)
        st.dataframe(cat_summary, use_container_width=True, hide_index=True)

        # --- Data Table & Export ---
        st.subheader("📑 Transaction Details")
        display_df = filtered_df.copy()
        display_df['Date'] = display_df['Date'].dt.strftime('%d-%m-%Y')
        st.dataframe(display_df, use_container_width=True, hide_index=True)

        if skipped_lines:
            with st.expander(f"🔧 Check Skipped Lines ({len(skipped_lines)} lines with a date but no detected amount)"):
                for sl in skipped_lines:
                    st.text(sl)

        st.markdown("### 📥 Download & Print")
        dl_col1, dl_col2, dl_col3 = st.columns([1, 1, 2])

        csv = display_df.to_csv(index=False).encode('utf-8')
        dl_col1.download_button(label="⬇️ Download CSV", data=csv, file_name="statement_analysis.csv", mime="text/csv")

        excel_data = convert_df_to_excel(filtered_df)
        dl_col2.download_button(label="⬇️ Download Excel", data=excel_data, file_name="statement_analysis.xlsx", mime="application/vnd.ms-excel")

        st.info("🖨️ **To Save as PDF or Print:** Press `Ctrl + P` (or `Cmd + P` on Mac) on your keyboard to print this entire dashboard view, and select 'Save as PDF' as your printer.")

    except Exception as e:
        err_msg = str(e).lower()
        if "password" in err_msg or "encrypt" in err_msg or "pdfpasswordincorrect" in type(e).__name__.lower():
            if not pdf_password:
                st.warning("🔒 This PDF is password-protected. Please enter the password in the box above and press **Enter**.")
            else:
                st.error("❌ Incorrect PDF password. Please check and try again.")
        else:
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
