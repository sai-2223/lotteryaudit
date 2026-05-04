import streamlit as st
import psycopg2
import psycopg2.extras
import pandas as pd
from fpdf import FPDF
import datetime

# ─── DATABASE CONNECTION ──────────────────────────────────
def get_conn():
    return psycopg2.connect(
        st.secrets["DB_URL"],
        cursor_factory=psycopg2.extras.RealDictCursor
    )

TICKET_BOOKS = {
    1:  {"tickets": 300, "max": 299},
    2:  {"tickets": 150, "max": 149},
    3:  {"tickets": 100, "max": 99},
    5:  {"tickets": 60,  "max": 59},
    10: {"tickets": 30,  "max": 29},
    20: {"tickets": 15,  "max": 14},
    25: {"tickets": 24,  "max": 23},
    30: {"tickets": 20,  "max": 19},
    50: {"tickets": 18,  "max": 17},
}

# ─── DB MIGRATION ─────────────────────────────────────────
def migrate_db():
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            ALTER TABLE lotteries
            ADD COLUMN IF NOT EXISTS box_number TEXT
        """)
        conn.commit()
        conn.close()
    except:
        pass

migrate_db()

# ─── DB HELPERS ───────────────────────────────────────────
def get_stores():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM stores ORDER BY name")
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_store(name, pin="0000"):
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO stores (name, pin) VALUES (%s, %s)",
            (name, pin)
        )
        conn.commit()
        conn.close()
        return True
    except:
        return False

def update_store_pin(store_id, pin):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE stores SET pin=%s WHERE id=%s",
        (pin, store_id)
    )
    conn.commit()
    conn.close()

def get_lotteries(store_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT * FROM lotteries
        WHERE store_id=%s AND active=1
        ORDER BY
            NULLIF(box_number, '') IS NULL,
            CAST(NULLIF(box_number, '0') AS INTEGER)
                ASC NULLS LAST,
            price ASC,
            name ASC
    """, (store_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def add_lottery(name, price, store_id,
                pack_number="", box_number=""):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO lotteries "
        "(name, price, pack_number, box_number, store_id, active) "
        "VALUES (%s, %s, %s, %s, %s, 1)",
        (name, price, pack_number, box_number, store_id)
    )
    conn.commit()
    conn.close()

def deactivate_lottery(lottery_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE lotteries SET active=0 WHERE id=%s",
        (lottery_id,)
    )
    conn.commit()
    conn.close()

def get_last_remaining(lottery_id, store_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT ae.current_remaining
        FROM audit_entries ae
        JOIN audits a ON ae.audit_id = a.id
        WHERE ae.lottery_id = %s AND a.store_id = %s
        ORDER BY a.date DESC, a.timestamp DESC
        LIMIT 1
    """, (lottery_id, store_id))
    row = cur.fetchone()
    conn.close()
    return row["current_remaining"] if row else None

def save_audit(store_id, audit_number, staff_name, entries):
    conn = get_conn()
    cur = conn.cursor()
    now = datetime.datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M:%S")

    cur.execute(
        "INSERT INTO audits (store_id, audit_number, staff_name, "
        "date, timestamp) VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (store_id, audit_number, staff_name, date_str, time_str)
    )
    audit_id = cur.fetchone()["id"]

    for entry in entries:
        prev = entry["previous_remaining"]
        curr = entry["current_remaining"]

        if prev is not None:
            if entry.get("book_complete"):
                sold = max(0, int(curr) - int(prev) + 1)
            else:
                sold = max(0, int(curr) - int(prev))
        else:
            sold = 0

        revenue = sold * entry["price"]

        cur.execute("""
            INSERT INTO audit_entries
            (audit_id, lottery_id, previous_remaining,
             current_remaining, tickets_sold, revenue,
             is_new_book, prev_change_reason)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            audit_id, entry["lottery_id"], prev, curr,
            sold, revenue, 0,
            entry.get("prev_reason", "")
        ))

        if entry.get("book_complete") and \
                entry.get("new_book_current", 0) > 0:
            new_curr = int(entry["new_book_current"])
            new_sold = new_curr
            new_revenue = new_sold * entry["price"]

            if entry.get("new_pack_number") or \
                    entry.get("new_box_number"):
                cur.execute("""
                    UPDATE lotteries
                    SET pack_number=%s, box_number=%s
                    WHERE id=%s
                """, (
                    entry.get("new_pack_number", ""),
                    entry.get("new_box_number", ""),
                    entry["lottery_id"]
                ))

            cur.execute("""
                INSERT INTO audit_entries
                (audit_id, lottery_id, previous_remaining,
                 current_remaining, tickets_sold, revenue,
                 is_new_book, prev_change_reason)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                audit_id, entry["lottery_id"],
                0, new_curr,
                new_sold, new_revenue,
                1, ""
            ))

    conn.commit()
    conn.close()
    return audit_id

def get_audit_history(store_id, date=None):
    conn = get_conn()
    cur = conn.cursor()
    query = """
        SELECT
            a.audit_number, a.staff_name, a.date,
            a.timestamp,
            l.name as lottery_name, l.price,
            l.pack_number, l.box_number,
            ae.previous_remaining,
            ae.current_remaining,
            ae.tickets_sold, ae.revenue,
            ae.is_new_book,
            ae.prev_change_reason
        FROM audits a
        JOIN audit_entries ae ON a.id = ae.audit_id
        JOIN lotteries l ON ae.lottery_id = l.id
        WHERE a.store_id = %s
    """
    params = [store_id]
    if date:
        query += " AND a.date = %s"
        params.append(date)
    query += " ORDER BY a.date DESC, a.timestamp DESC," \
             " a.audit_number ASC"
    cur.execute(query, params)
    rows = cur.fetchall()
    conn.close()
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame([dict(r) for r in rows])

def get_today_audit_count(store_id):
    conn = get_conn()
    cur = conn.cursor()
    today = datetime.date.today().strftime("%Y-%m-%d")
    cur.execute(
        "SELECT COUNT(*) as cnt FROM audits "
        "WHERE store_id=%s AND date=%s",
        (store_id, today)
    )
    row = cur.fetchone()
    conn.close()
    return row["cnt"] if row else 0

def get_lottery_id(name, store_id):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM lotteries "
        "WHERE name=%s AND store_id=%s "
        "ORDER BY id DESC LIMIT 1",
        (name, store_id)
    )
    row = cur.fetchone()
    conn.close()
    return row["id"] if row else None

# ─── PDF REPORT ───────────────────────────────────────────
def generate_report_pdf(store_name, date, audit_data):
    pdf = FPDF()
    pdf.add_page()
    pdf.set_margins(15, 15, 15)
    pdf.set_auto_page_break(auto=True, margin=15)

    pdf.set_fill_color(26, 95, 71)
    pdf.rect(0, 0, 210, 20, "F")
    pdf.set_font("Helvetica", "B", 14)
    pdf.set_text_color(255, 255, 255)
    pdf.set_xy(15, 5)
    pdf.cell(
        0, 10,
        f"Lottery Audit Report - {store_name}",
        ln=False
    )
    pdf.set_font("Helvetica", "", 9)
    pdf.set_xy(140, 7)
    pdf.cell(0, 8, f"Date: {date}", ln=True)
    pdf.ln(8)

    for audit_num in sorted(
        audit_data["audit_number"].unique()
    ):
        audit_rows = audit_data[
            audit_data["audit_number"] == audit_num
        ]
        staff = audit_rows["staff_name"].iloc[0]
        time = audit_rows["timestamp"].iloc[0]

        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(26, 95, 71)
        pdf.cell(
            0, 8,
            f"Audit #{audit_num}  -  "
            f"Staff: {staff}  -  Time: {time}",
            ln=True
        )
        pdf.ln(2)

        pdf.set_fill_color(26, 95, 71)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(35, 7, "Lottery", fill=True)
        pdf.cell(14, 7, "Box", fill=True)
        pdf.cell(18, 7, "Pack No.", fill=True)
        pdf.cell(12, 7, "Price", fill=True)
        pdf.cell(20, 7, "Prev Ticket#", fill=True)
        pdf.cell(20, 7, "Curr Ticket#", fill=True)
        pdf.cell(16, 7, "Sold", fill=True)
        pdf.cell(20, 7, "Revenue", fill=True)
        pdf.cell(12, 7, "New Book", fill=True)
        pdf.ln()

        pdf.set_font("Helvetica", "", 9)
        total_rev = 0
        for i, (_, row) in enumerate(
            audit_rows.iterrows()
        ):
            pdf.set_fill_color(235, 248, 242) \
                if i % 2 == 0 \
                else pdf.set_fill_color(255, 255, 255)
            pdf.set_text_color(40, 40, 40)
            name = str(row["lottery_name"])
            pack = str(row["pack_number"]) \
                if row["pack_number"] else "-"
            box = str(row["box_number"]) \
                if row.get("box_number") else "-"
            prev_str = str(
                int(row["previous_remaining"])
            ) if row["previous_remaining"] \
                is not None else "-"
            new_book = "Yes" if row["is_new_book"] else ""
            pdf.cell(35, 6, name[:18], fill=True)
            pdf.cell(14, 6, box[:6], fill=True)
            pdf.cell(18, 6, pack[:10], fill=True)
            pdf.cell(
                12, 6, f"${row['price']}", fill=True
            )
            pdf.cell(20, 6, prev_str, fill=True)
            pdf.cell(
                20, 6,
                str(int(row["current_remaining"])),
                fill=True
            )
            pdf.cell(
                16, 6,
                str(int(row["tickets_sold"])),
                fill=True
            )
            pdf.cell(
                20, 6,
                f"${row['revenue']:.2f}",
                fill=True
            )
            pdf.cell(12, 6, new_book, fill=True)
            pdf.ln()
            total_rev += row["revenue"]

        pdf.set_fill_color(195, 230, 215)
        pdf.set_text_color(20, 80, 60)
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(155, 7, "AUDIT TOTAL", fill=True)
        pdf.cell(
            12, 7, f"${total_rev:.2f}", fill=True
        )
        pdf.ln(10)

    daily_total = audit_data["revenue"].sum()
    pdf.set_fill_color(26, 95, 71)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(
        0, 10,
        f"  DAILY TOTAL REVENUE:  "
        f"${daily_total:.2f}",
        fill=True, ln=True
    )
    return bytes(pdf.output())

# ─── PAGE CONFIG ──────────────────────────────────────────
st.set_page_config(
    page_title="Lottery Audit",
    page_icon="🎟️",
    layout="wide",
    initial_sidebar_state="expanded"
)

st.markdown("""
<style>
    .stApp { background-color: #f0f4f8; }

    /* ── MOBILE SIDEBAR FIX ── */
    [data-testid="stSidebar"] {
        background: #ffffff !important;
        border-right: 1px solid #d0dce8 !important;
        box-shadow: 2px 0 8px rgba(0,0,0,0.06);
        min-width: 250px !important;
        transform: none !important;
        visibility: visible !important;
    }
    [data-testid="stSidebarCollapsedControl"] {
        display: none !important;
    }
    section[data-testid="stSidebar"] > div {
        padding-top: 1rem !important;
    }
    @media (max-width: 768px) {
        [data-testid="stSidebar"] {
            width: 250px !important;
            min-width: 250px !important;
            position: fixed !important;
            height: 100vh !important;
            z-index: 999 !important;
            transform: none !important;
            left: 0 !important;
        }
        .main .block-container {
            padding-left: 260px !important;
        }
    }

    [data-testid="stMetricValue"] {
        font-size: 1.6rem !important;
        font-weight: 700 !important;
        color: #1a5f47 !important;
    }
    [data-testid="stMetricLabel"] {
        color: #5a7a8a !important;
        font-size: 13px !important;
    }
    [data-testid="metric-container"] {
        background: #ffffff;
        border: 1px solid #d0dce8;
        border-radius: 12px;
        padding: .85rem 1.2rem;
        box-shadow: 0 2px 6px rgba(0,0,0,0.05);
    }
    .stTextInput input, .stNumberInput input {
        background: #ffffff !important;
        border: 1px solid #c0d0dc !important;
        border-radius: 8px !important;
        color: #1a2a3a !important;
        font-size: 14px !important;
    }
    .stTextInput input:focus,
    .stNumberInput input:focus {
        border-color: #1a5f47 !important;
        box-shadow: 0 0 0 2px
            rgba(26,95,71,0.12) !important;
    }
    .stSelectbox > div > div {
        background: #ffffff !important;
        border: 1px solid #c0d0dc !important;
        border-radius: 8px !important;
        color: #1a2a3a !important;
    }
    .stButton button {
        background: #ffffff !important;
        border: 1px solid #c0d0dc !important;
        border-radius: 8px !important;
        color: #2a4a5a !important;
        font-size: 13px !important;
        transition: all 0.2s !important;
    }
    .stButton button:hover {
        border-color: #1a5f47 !important;
        color: #1a5f47 !important;
        background: #f0faf5 !important;
    }
    .stButton button[kind="primary"] {
        background: linear-gradient(
            135deg, #1a5f47, #0e8a5f) !important;
        border: none !important;
        color: #ffffff !important;
        font-weight: 600 !important;
        box-shadow: 0 2px 8px
            rgba(26,95,71,0.25) !important;
    }
    .stButton button[kind="primary"]:hover {
        opacity: 0.9 !important;
        color: #ffffff !important;
    }
    .stDownloadButton button {
        background: #ffffff !important;
        border: 1px solid #1a5f47 !important;
        color: #1a5f47 !important;
        border-radius: 8px !important;
        font-weight: 500 !important;
    }
    .stTabs [data-baseweb="tab-list"] {
        background: #e8f0f5 !important;
        border-radius: 10px !important;
        padding: 4px !important;
    }
    .stTabs [data-baseweb="tab"] {
        background: transparent !important;
        color: #5a7a8a !important;
        border-radius: 7px !important;
    }
    .stTabs [aria-selected="true"] {
        background: #ffffff !important;
        color: #1a5f47 !important;
        font-weight: 600 !important;
        box-shadow: 0 1px 4px
            rgba(0,0,0,0.1) !important;
    }
    [data-testid="stDataFrame"] {
        border: 1px solid #d0dce8 !important;
        border-radius: 10px !important;
        overflow: hidden !important;
        box-shadow: 0 2px 6px
            rgba(0,0,0,0.04) !important;
    }
    .streamlit-expanderHeader {
        background: #ffffff !important;
        border: 1px solid #d0dce8 !important;
        border-radius: 8px !important;
        color: #2a4a5a !important;
    }
    h1 {
        color: #1a2a3a !important;
        font-size: 1.8rem !important;
    }
    h2 { color: #1a2a3a !important; }
    h3 { color: #2a4a5a !important; }
    hr { border-color: #d0dce8 !important; }
    #MainMenu, footer, header { visibility: hidden; }
    .new-badge {
        background: #e8f5ee;
        border: 1px solid #1a5f47;
        color: #1a5f47;
        border-radius: 20px;
        padding: 1px 8px;
        font-size: 11px;
        margin-left: 6px;
    }
    .sold-green {
        color: #1a5f47;
        font-weight: 700;
    }
    .info-bar {
        background: #ffffff;
        border: 1px solid #d0dce8;
        border-radius: 12px;
        padding: 1rem 1.5rem;
        margin-bottom: 1.25rem;
        display: flex;
        gap: 2.5rem;
        flex-wrap: wrap;
        box-shadow: 0 2px 6px rgba(0,0,0,0.04);
    }
    .info-label {
        color: #7a9ab0;
        font-size: 12px;
        margin-bottom: 2px;
    }
    .info-value {
        color: #1a2a3a;
        font-weight: 600;
        font-size: 15px;
    }
    .info-value-accent {
        color: #1a5f47;
        font-weight: 700;
        font-size: 1.2rem;
    }
    .col-header {
        font-size: 11px;
        color: #7a9ab0;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        padding-bottom: 4px;
    }
    .cell-text {
        padding: .35rem 0;
        color: #1a2a3a;
        font-size: 14px;
    }
    .cell-muted {
        padding: .35rem 0;
        color: #8aaabb;
        font-size: 14px;
    }
    .cell-price {
        padding: .35rem 0;
        color: #c47a00;
        font-weight: 600;
        font-size: 14px;
    }
    .cell-revenue {
        padding: .35rem 0;
        color: #1a5f47;
        font-weight: 700;
        font-size: 14px;
    }
    .total-bar {
        background: #e8f5ee;
        border: 1px solid #aadcc2;
        border-radius: 10px;
        padding: .75rem 1rem;
        margin-top: .5rem;
        display: flex;
        gap: 2rem;
        align-items: center;
    }
    .audit-summary-card {
        background: #ffffff;
        border: 1px solid #d0dce8;
        border-radius: 10px;
        padding: .75rem 1.25rem;
        margin: .4rem 0;
        display: flex;
        justify-content: space-between;
        align-items: center;
        box-shadow: 0 1px 4px rgba(0,0,0,0.04);
    }
    .del-btn button {
        background: #fff5f5 !important;
        border: 1px solid #ffcccc !important;
        color: #cc3333 !important;
        border-radius: 8px !important;
    }
    .del-btn button:hover {
        background: #ffe0e0 !important;
        border-color: #cc3333 !important;
        color: #cc3333 !important;
    }
    .login-box {
        max-width: 420px;
        margin: 4rem auto;
        background: #ffffff;
        border: 1px solid #d0dce8;
        border-radius: 16px;
        padding: 2.5rem;
        box-shadow: 0 4px 20px rgba(0,0,0,0.08);
        text-align: center;
    }
    .new-book-row {
        background: #f0faf5;
        border: 1px solid #aadcc2;
        border-radius: 8px;
        padding: .4rem .75rem;
        margin: .25rem 0;
    }
</style>
""", unsafe_allow_html=True)

# ─── LOGIN ────────────────────────────────────────────────
if "logged_in_store" not in st.session_state:
    st.session_state.logged_in_store = None
    st.session_state.logged_in_store_id = None

if not st.session_state.logged_in_store:
    st.markdown("""
    <div class='login-box'>
        <div style='font-size:3.5rem'>🎟️</div>
        <h2 style='color:#1a5f47;margin:.5rem 0'>
            Lottery Audit</h2>
        <p style='color:#7a9ab0;font-size:14px;
            margin-bottom:1.5rem'>
            Select your store and enter PIN
            to continue</p>
    </div>
    """, unsafe_allow_html=True)

    col1, col2, col3 = st.columns([1, 2, 1])
    with col2:
        stores = get_stores()
        if not stores:
            st.info("No stores set up yet.")
            st.stop()
        store_names = [s["name"] for s in stores]
        selected = st.selectbox(
            "Select Store", store_names
        )
        pin_input = st.text_input(
            "Store PIN", type="password",
            placeholder="Enter PIN"
        )
        if st.button(
            "Login", type="primary",
            use_container_width=True
        ):
            store = next(
                (s for s in stores
                 if s["name"] == selected),
                None
            )
            if store and \
                    str(store.get("pin","0000")) \
                    == pin_input:
                st.session_state.logged_in_store = \
                    selected
                st.session_state\
                    .logged_in_store_id = store["id"]
                st.rerun()
            else:
                st.error(
                    "Wrong PIN. Please try again."
                )
    st.stop()

# ─── SIDEBAR ──────────────────────────────────────────────
selected_store = st.session_state.logged_in_store
store_id = st.session_state.logged_in_store_id

with st.sidebar:
    st.markdown(
        "<h2 style='color:#1a5f47;font-size:1.3rem;"
        "margin-bottom:.5rem'>🎟️ Lottery Audit</h2>",
        unsafe_allow_html=True
    )
    st.markdown(
        f"<div style='background:#e8f5ee;"
        f"border-radius:8px;padding:.5rem 1rem;"
        f"font-size:13px;color:#1a5f47;"
        f"margin-bottom:.5rem'>"
        f"🏪 {selected_store}</div>",
        unsafe_allow_html=True
    )
    st.markdown("<hr>", unsafe_allow_html=True)

    page = st.radio(
        "Navigation",
        ["📋 New Audit", "📊 Reports", "⚙️ Manage"],
        label_visibility="collapsed"
    )

    st.markdown("<hr>", unsafe_allow_html=True)
    staff_name = st.text_input(
        "👤 Your Name",
        placeholder="Enter your name"
    )

    st.markdown("<hr>", unsafe_allow_html=True)
    if st.button("🚪 Logout"):
        st.session_state.logged_in_store = None
        st.session_state.logged_in_store_id = None
        if "audit_entries" in st.session_state:
            del st.session_state["audit_entries"]
        st.rerun()

    st.markdown(
        "<p style='color:#aaa;font-size:11px;"
        "margin-top:1rem'>"
        "Powered by Streamlit + Supabase</p>",
        unsafe_allow_html=True
    )

# ─── PAGE: NEW AUDIT ──────────────────────────────────────
if page == "📋 New Audit":
    st.markdown(
        "<h1>📋 New Audit Entry</h1>",
        unsafe_allow_html=True
    )

    if not staff_name:
        st.warning(
            "Please enter your name in the sidebar."
        )
        st.stop()

    lotteries = get_lotteries(store_id)
    if not lotteries:
        st.info(
            "No lotteries set up. "
            "Go to Manage to add some."
        )
        st.stop()

    today = datetime.date.today().strftime("%Y-%m-%d")
    audit_count = get_today_audit_count(store_id)
    audit_number = audit_count + 1

    st.markdown(f"""
    <div class='info-bar'>
        <div><div class='info-label'>Store</div>
        <div class='info-value'>
            {selected_store}</div></div>
        <div><div class='info-label'>Date</div>
        <div class='info-value'>{today}</div></div>
        <div><div class='info-label'>Audit #</div>
        <div class='info-value-accent'>
            {audit_number}</div></div>
        <div><div class='info-label'>Staff</div>
        <div class='info-value'>
            {staff_name if staff_name else '-'}
        </div></div>
    </div>
    """, unsafe_allow_html=True)

    if ("audit_entries" not in st.session_state or
            st.session_state.get("audit_store")
            != store_id):
        entries = []
        for lot in lotteries:
            prev = get_last_remaining(
                lot["id"], store_id
            )
            entries.append({
                "lottery_id": lot["id"],
                "lottery_name": lot["name"],
                "price": lot["price"],
                "pack_number":
                    lot.get("pack_number", "") or "",
                "box_number":
                    lot.get("box_number", "") or "",
                "previous_remaining": prev,
                "auto_previous_remaining": prev,
                "current_remaining":
                    prev if prev is not None else 0,
                "is_new_book": False,
                "book_complete": False,
                "new_pack_number": "",
                "new_box_number": "",
                "new_book_current": 0,
                "old_book_prev": None,
                "prev_reason": ""
            })
        st.session_state.audit_entries = entries
        st.session_state.audit_store = store_id

    entries = st.session_state.audit_entries

    hc = st.columns([3, 2, 1, 1, 1, 1, 1, 0.5])
    for col, label in zip(hc, [
        "Lottery", "Pack / Box", "Price",
        "Prev Ticket #", "Curr Ticket #",
        "Sold", "Revenue", ""
    ]):
        col.markdown(
            f"<div class='col-header'>{label}</div>",
            unsafe_allow_html=True
        )

    st.markdown(
        "<hr style='margin:.4rem 0 .75rem'>",
        unsafe_allow_html=True
    )

    total_revenue = 0
    total_sold = 0

    for i, entry in enumerate(entries):
        max_val = TICKET_BOOKS.get(
            entry["price"], {}
        ).get("max", 999)

        cols = st.columns([3, 2, 1, 1, 1, 1, 1, 0.5])

        with cols[0]:
            st.markdown(
                f"<div class='cell-text'>"
                f"{entry['lottery_name']}</div>",
                unsafe_allow_html=True
            )

        with cols[1]:
            pack = entry.get("pack_number", "")
            box = entry.get("box_number", "")
            parts = []
            if pack:
                parts.append(f"Pack: {pack}")
            if box:
                parts.append(f"Box: {box}")
            display = " | ".join(parts) \
                if parts else "-"
            st.markdown(
                f"<div class='cell-muted'>"
                f"{display}</div>",
                unsafe_allow_html=True
            )

        with cols[2]:
            st.markdown(
                f"<div class='cell-price'>"
                f"${entry['price']}</div>",
                unsafe_allow_html=True
            )

        with cols[3]:
            auto_prev = entry.get(
                "auto_previous_remaining"
            )
            prev_default = int(
                entry["previous_remaining"]
            ) if entry["previous_remaining"] \
                is not None else 0

            edited_prev = st.number_input(
                f"prev_{i}",
                min_value=0, max_value=max_val,
                value=prev_default,
                key=f"prev_{i}",
                label_visibility="collapsed"
            )
            entries[i]["previous_remaining"] = \
                edited_prev

            if (auto_prev is not None and
                    not entry.get("book_complete") and
                    edited_prev != int(auto_prev)):
                st.markdown(
                    "<div style='font-size:11px;"
                    "color:#b07a00;margin-top:1px'>"
                    "⚠️ Manually changed</div>",
                    unsafe_allow_html=True
                )

        with cols[4]:
            if entry.get("book_complete"):
                st.markdown(
                    f"<div class='cell-muted' "
                    f"style='padding:.6rem 0'>"
                    f"{max_val} "
                    f"<span style='font-size:11px;"
                    f"color:#1a5f47'>(complete)"
                    f"</span></div>",
                    unsafe_allow_html=True
                )
                entries[i]["current_remaining"] = \
                    max_val
                curr = max_val
            else:
                curr = st.number_input(
                    f"remaining_{i}",
                    min_value=0, max_value=max_val,
                    value=int(
                        entry["current_remaining"]
                    ),
                    key=f"curr_{i}",
                    label_visibility="collapsed"
                )
                entries[i]["current_remaining"] = curr

            book_complete = st.checkbox(
                "Book Complete",
                key=f"bc_{i}",
                value=entry.get("book_complete", False)
            )
            if book_complete != \
                    entry.get("book_complete"):
                entries[i]["book_complete"] = \
                    book_complete
                if book_complete:
                    entries[i][
                        "current_remaining"
                    ] = max_val
                else:
                    entries[i]["new_pack_number"] = ""
                    entries[i]["new_box_number"] = ""
                    entries[i]["new_book_current"] = 0

        with cols[5]:
            prev_val = entries[i]["previous_remaining"]
            if prev_val is not None:
                if entry.get("book_complete"):
                    old_sold = max(
                        0,
                        int(curr) - int(prev_val) + 1
                    )
                else:
                    old_sold = max(
                        0, int(curr) - int(prev_val)
                    )
                new_sold = int(
                    entry.get("new_book_current", 0)
                ) if entry.get("book_complete") else 0
                total_sold_row = old_sold + new_sold
            else:
                total_sold_row = 0

            color = "#1a5f47" \
                if total_sold_row > 0 else "#8aaabb"
            st.markdown(
                f"<div class='sold-green' "
                f"style='padding:.35rem 0;"
                f"color:{color}'>"
                f"{total_sold_row}</div>",
                unsafe_allow_html=True
            )
            total_sold += total_sold_row

        with cols[6]:
            rev = total_sold_row * entry["price"]
            total_revenue += rev
            st.markdown(
                f"<div class='cell-revenue'>"
                f"${rev:.2f}</div>",
                unsafe_allow_html=True
            )

        with cols[7]:
            st.markdown(
                "<div style='padding:.2rem 0'></div>",
                unsafe_allow_html=True
            )
            with st.container():
                st.markdown(
                    "<div class='del-btn'>",
                    unsafe_allow_html=True
                )
                if st.button(
                    "🗑️", key=f"del_{i}",
                    help="Remove from this audit"
                ):
                    entries.pop(i)
                    st.session_state.audit_entries = \
                        entries
                    st.rerun()
                st.markdown(
                    "</div>", unsafe_allow_html=True
                )

        auto_prev = entries[i].get(
            "auto_previous_remaining"
        )
        if (auto_prev is not None and
                not entries[i].get("book_complete") and
                entries[i]["previous_remaining"] !=
                int(auto_prev)):
            reason_cols = st.columns([0.5, 6, 0.5])
            with reason_cols[1]:
                reason = st.text_input(
                    f"Reason for changing previous "
                    f"ticket # "
                    f"(was {int(auto_prev)}, "
                    f"now {entries[i]['previous_remaining']})",
                    value=entry.get("prev_reason", ""),
                    key=f"reason_{i}",
                    placeholder=
                    "e.g. Previous entry was incorrect"
                )
                entries[i]["prev_reason"] = reason

        if entry.get("book_complete"):
            st.markdown(
                "<div class='new-book-row'>",
                unsafe_allow_html=True
            )
            new_cols = st.columns(
                [3, 2, 1, 1, 1, 1, 1, 0.5]
            )

            with new_cols[0]:
                st.markdown(
                    f"<div class='cell-text' "
                    f"style='color:#1a5f47'>"
                    f"{entry['lottery_name']} "
                    f"<span class='new-badge'>"
                    f"NEW BOOK</span></div>",
                    unsafe_allow_html=True
                )

            with new_cols[1]:
                new_pack = st.text_input(
                    "New Pack #",
                    value=entry.get(
                        "new_pack_number", ""
                    ),
                    key=f"new_pack_{i}",
                    placeholder="New pack #"
                )
                new_box = st.text_input(
                    "New Box #",
                    value=entry.get(
                        "new_box_number", ""
                    ),
                    key=f"new_box_{i}",
                    placeholder="New box #"
                )
                entries[i]["new_pack_number"] = new_pack
                entries[i]["new_box_number"] = new_box

            with new_cols[2]:
                st.markdown(
                    f"<div class='cell-price'>"
                    f"${entry['price']}</div>",
                    unsafe_allow_html=True
                )

            with new_cols[3]:
                st.markdown(
                    "<div class='cell-muted' "
                    "style='padding:.6rem 0'>"
                    "0 (start)</div>",
                    unsafe_allow_html=True
                )

            with new_cols[4]:
                new_curr = st.number_input(
                    f"new_curr_{i}",
                    min_value=0, max_value=max_val,
                    value=int(
                        entry.get("new_book_current", 0)
                    ),
                    key=f"new_curr_{i}",
                    label_visibility="collapsed"
                )
                entries[i]["new_book_current"] = new_curr

            with new_cols[5]:
                st.markdown(
                    f"<div class='sold-green' "
                    f"style='padding:.35rem 0'>"
                    f"{new_curr}</div>",
                    unsafe_allow_html=True
                )

            with new_cols[6]:
                new_rev = new_curr * entry["price"]
                st.markdown(
                    f"<div class='cell-revenue'>"
                    f"${new_rev:.2f}</div>",
                    unsafe_allow_html=True
                )

            with new_cols[7]:
                st.markdown(
                    "<div style='padding:.35rem 0;"
                    "color:#888;font-size:11px'>"
                    "new</div>",
                    unsafe_allow_html=True
                )

            st.markdown(
                "</div>", unsafe_allow_html=True
            )

        st.markdown(
            "<hr style='margin:.3rem 0;"
            "border-color:#e8eef4'>",
            unsafe_allow_html=True
        )

    st.markdown(f"""
    <div class='total-bar'>
        <div style='font-size:15px;font-weight:700;
        color:#1a2a3a;flex:1'>TOTAL</div>
        <div>
            <span style='color:#7a9ab0;font-size:12px'>
                Tickets Sold</span><br>
            <span style='color:#1a5f47;font-weight:700;
            font-size:1.2rem'>{total_sold}</span>
        </div>
        <div>
            <span style='color:#7a9ab0;font-size:12px'>
                Total Revenue</span><br>
            <span style='color:#1a5f47;font-weight:700;
            font-size:1.4rem'>${total_revenue:.2f}</span>
        </div>
    </div>
    """, unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)

    with st.expander("+ Add Lottery Mid-Audit"):
        st.markdown(
            "<p style='color:#7a9ab0;font-size:13px'>"
            "Use this when a new lottery is added "
            "between audits</p>",
            unsafe_allow_html=True
        )
        nc1, nc2, nc3, nc4, nc5 = st.columns(5)
        with nc1:
            new_lot_name = st.text_input(
                "Lottery Name", key="new_lot_name"
            )
        with nc2:
            new_lot_price = st.selectbox(
                "Price",
                list(TICKET_BOOKS.keys()),
                key="new_lot_price"
            )
        with nc3:
            new_pack = st.text_input(
                "Pack Number",
                placeholder="e.g. 004521",
                key="new_pack"
            )
        with nc4:
            new_box = st.text_input(
                "Box Number",
                placeholder="e.g. 1",
                key="new_box"
            )
        with nc5:
            new_lot_type = st.radio(
                "Book type",
                ["New Book", "Existing Book"],
                key="new_lot_type",
                horizontal=True
            )

        if st.button(
            "Add to This Audit", key="add_lot_btn"
        ):
            if new_lot_name:
                add_lottery(
                    new_lot_name, new_lot_price,
                    store_id, new_pack, new_box
                )
                new_id = get_lottery_id(
                    new_lot_name, store_id
                )
                prev = 0 \
                    if new_lot_type == "New Book" \
                    else None
                entries.append({
                    "lottery_id": new_id,
                    "lottery_name": new_lot_name,
                    "price": new_lot_price,
                    "pack_number": new_pack,
                    "box_number": new_box,
                    "previous_remaining": prev,
                    "auto_previous_remaining": prev,
                    "current_remaining": 0,
                    "is_new_book":
                        new_lot_type == "New Book",
                    "book_complete": False,
                    "new_pack_number": "",
                    "new_box_number": "",
                    "new_book_current": 0,
                    "old_book_prev": None,
                    "prev_reason": ""
                })
                st.session_state.audit_entries = \
                    entries
                st.success(
                    f"Added {new_lot_name} "
                    f"(${new_lot_price}) "
                    f"Pack #{new_pack} "
                    f"Box #{new_box} "
                    f"- {new_lot_type}"
                )
                st.rerun()

    save_col, _ = st.columns([2, 5])
    with save_col:
        if st.button(
            "💾 Save Audit", type="primary",
            use_container_width=True
        ):
            if not staff_name:
                st.error(
                    "Please enter your name "
                    "in the sidebar."
                )
            else:
                missing_reasons = []
                for entry in entries:
                    auto_prev = entry.get(
                        "auto_previous_remaining"
                    )
                    if (auto_prev is not None and
                            not entry.get(
                                "book_complete") and
                            entry["previous_remaining"]
                            != int(auto_prev) and
                            not entry.get(
                                "prev_reason",
                                "").strip()):
                        missing_reasons.append(
                            entry["lottery_name"]
                        )
                if missing_reasons:
                    st.error(
                        f"Please enter a reason for "
                        f"changing the previous "
                        f"ticket # on: "
                        f"{', '.join(missing_reasons)}"
                    )
                else:
                    final_entries = [{
                        "lottery_id": e["lottery_id"],
                        "previous_remaining":
                            e["previous_remaining"],
                        "current_remaining":
                            e["current_remaining"],
                        "price": e["price"],
                        "is_new_book":
                            e.get("is_new_book", False),
                        "book_complete":
                            e.get(
                                "book_complete", False
                            ),
                        "new_book_current":
                            e.get(
                                "new_book_current", 0
                            ),
                        "new_pack_number":
                            e.get(
                                "new_pack_number", ""
                            ),
                        "new_box_number":
                            e.get("new_box_number", ""),
                        "old_book_prev":
                            e.get("old_book_prev"),
                        "prev_reason":
                            e.get("prev_reason", "")
                    } for e in entries]
                    save_audit(
                        store_id, audit_number,
                        staff_name, final_entries
                    )
                    del st.session_state[
                        "audit_entries"
                    ]
                    st.success(
                        f"Audit #{audit_number} saved! "
                        f"Total revenue: "
                        f"${total_revenue:.2f}"
                    )
                    st.balloons()

# ─── PAGE: REPORTS ────────────────────────────────────────
elif page == "📊 Reports":
    st.markdown(
        "<h1>📊 Audit Reports</h1>",
        unsafe_allow_html=True
    )

    report_date = st.date_input(
        "Select Date",
        value=datetime.date.today()
    )
    date_str = report_date.strftime("%Y-%m-%d")
    data = get_audit_history(store_id, date_str)

    if data.empty:
        st.info(
            f"No audits found for "
            f"{selected_store} on {date_str}"
        )
        st.stop()

    st.markdown("<br>", unsafe_allow_html=True)
    m1, m2, m3 = st.columns(3)
    m1.metric(
        "Audits Today",
        data["audit_number"].nunique()
    )
    m2.metric(
        "Total Tickets Sold",
        int(data["tickets_sold"].sum())
    )
    m3.metric(
        "Total Revenue",
        f"${data['revenue'].sum():.2f}"
    )

    st.markdown("<hr>", unsafe_allow_html=True)

    for audit_num in sorted(
        data["audit_number"].unique()
    ):
        audit_rows = data[
            data["audit_number"] == audit_num
        ]
        staff = audit_rows["staff_name"].iloc[0]
        time = audit_rows["timestamp"].iloc[0]
        audit_rev = audit_rows["revenue"].sum()

        st.markdown(f"""
        <div class='audit-summary-card'>
            <div style='color:#1a2a3a;
                font-weight:600'>
                Audit #{audit_num}</div>
            <div style='color:#7a9ab0;
                font-size:13px'>
                Staff: {staff}</div>
            <div style='color:#7a9ab0;
                font-size:13px'>
                Time: {time}</div>
            <div style='color:#1a5f47;
                font-weight:700;font-size:1.1rem'>
                ${audit_rev:.2f}</div>
        </div>
        """, unsafe_allow_html=True)

        display_df = audit_rows[[
            "lottery_name", "box_number",
            "pack_number", "price",
            "previous_remaining",
            "current_remaining",
            "tickets_sold", "revenue",
            "is_new_book", "prev_change_reason"
        ]].copy()
        display_df.columns = [
            "Lottery", "Box No.", "Pack No.",
            "Price $", "Prev Ticket #",
            "Curr Ticket #", "Tickets Sold",
            "Revenue $", "New Book", "Edit Reason"
        ]
        display_df["Revenue $"] = \
            display_df["Revenue $"].apply(
                lambda x: f"${x:.2f}"
            )
        display_df["Pack No."] = \
            display_df["Pack No."].fillna("-")
        display_df["Box No."] = \
            display_df["Box No."].fillna("-")
        display_df["New Book"] = \
            display_df["New Book"].apply(
                lambda x: "✅ Yes" if x else ""
            )
        display_df["Edit Reason"] = \
            display_df["Edit Reason"].fillna("")
        st.dataframe(
            display_df,
            use_container_width=True,
            hide_index=True
        )

    st.markdown("<hr>", unsafe_allow_html=True)
    st.markdown(
        "<h3>Audit Comparison</h3>",
        unsafe_allow_html=True
    )
    comparison = data.groupby("audit_number").agg(
        Tickets_Sold=("tickets_sold", "sum"),
        Revenue=("revenue", "sum")
    ).reset_index()
    comparison.columns = [
        "Audit #", "Tickets Sold", "Revenue"
    ]
    comparison["Revenue"] = \
        comparison["Revenue"].apply(
            lambda x: f"${x:.2f}"
        )
    st.dataframe(
        comparison,
        use_container_width=True,
        hide_index=True
    )

    st.markdown("<hr>", unsafe_allow_html=True)
    pdf_bytes = generate_report_pdf(
        selected_store, date_str, data
    )
    st.download_button(
        label="Download PDF Report",
        data=pdf_bytes,
        file_name=f"lottery_audit_"
                  f"{selected_store}_{date_str}.pdf",
        mime="application/pdf"
    )

# ─── PAGE: MANAGE ─────────────────────────────────────────
elif page == "⚙️ Manage":
    st.markdown(
        "<h1>Manage Stores & Lotteries</h1>",
        unsafe_allow_html=True
    )

    tab1, tab2, tab3 = st.tabs(
        ["🏪 Stores", "🎟️ Lotteries", "🔑 PIN"]
    )

    with tab1:
        st.markdown(
            "<h3>Add New Store</h3>",
            unsafe_allow_html=True
        )
        nc1, nc2, nc3 = st.columns([3, 1, 1])
        with nc1:
            new_store = st.text_input(
                "Store Name",
                placeholder="e.g. Main St Gas Station"
            )
        with nc2:
            new_store_pin = st.text_input(
                "PIN",
                placeholder="e.g. 1234",
                max_chars=6
            )
        with nc3:
            st.markdown(
                "<br>", unsafe_allow_html=True
            )
            if st.button("Add Store", type="primary"):
                if new_store and new_store_pin:
                    if add_store(
                        new_store, new_store_pin
                    ):
                        st.success(
                            f"Store '{new_store}' added!"
                        )
                        st.rerun()
                    else:
                        st.error(
                            "Store already exists."
                        )
                else:
                    st.error(
                        "Enter both store name and PIN."
                    )

        st.markdown("<hr>", unsafe_allow_html=True)
        st.markdown(
            "<h3>All Stores</h3>",
            unsafe_allow_html=True
        )
        stores = get_stores()
        if stores:
            for s in stores:
                sc = st.columns([3, 1])
                with sc[0]:
                    st.markdown(
                        f"<div class='cell-text'>"
                        f"{s['name']}</div>",
                        unsafe_allow_html=True
                    )
                with sc[1]:
                    pin_len = len(
                        str(s.get("pin", "0000"))
                    )
                    st.markdown(
                        f"<div class='cell-muted'>"
                        f"PIN: "
                        f"{'*' * pin_len}</div>",
                        unsafe_allow_html=True
                    )
        else:
            st.info("No stores added yet.")

    with tab2:
        st.markdown(
            f"<h3>Add Lottery to "
            f"{selected_store}</h3>",
            unsafe_allow_html=True
        )

        lc1, lc2, lc3, lc4, lc5 = st.columns(
            [3, 1, 2, 1, 1]
        )
        with lc1:
            lot_name = st.text_input(
                "Lottery Name",
                placeholder="e.g. Gold Rush $5"
            )
        with lc2:
            lot_price = st.selectbox(
                "Ticket Price",
                list(TICKET_BOOKS.keys())
            )
        with lc3:
            lot_pack = st.text_input(
                "Pack Number",
                placeholder="e.g. 004521"
            )
        with lc4:
            lot_box = st.text_input(
                "Box Number",
                placeholder="e.g. 1"
            )
        with lc5:
            st.markdown(
                "<br>", unsafe_allow_html=True
            )
            if st.button(
                "Add Lottery", type="primary"
            ):
                if lot_name:
                    add_lottery(
                        lot_name, lot_price,
                        store_id, lot_pack, lot_box
                    )
                    st.success(
                        f"Added '{lot_name}' "
                        f"(${lot_price}) "
                        f"Pack #{lot_pack} "
                        f"Box #{lot_box}"
                    )
                    st.rerun()

        st.markdown(f"""
        <div style='background:#f8fbf9;
        border:1px solid #c8e0d4;
        border-radius:8px;padding:.75rem 1rem;
        margin:1rem 0;font-size:13px;
        color:#4a7a6a'>
        Book sizes: $1=300 (0-299) | $2=150 (0-149)
        | $3=100 (0-99) | $5=60 (0-59) |
        $10=30 (0-29) | $20=15 (0-14) |
        $25=24 (0-23) | $30=20 (0-19) |
        $50=18 (0-17)
        </div>
        """, unsafe_allow_html=True)

        st.markdown("<hr>", unsafe_allow_html=True)
        st.markdown(
            f"<h3>Lotteries for "
            f"{selected_store}</h3>",
            unsafe_allow_html=True
        )

        lots = get_lotteries(store_id)
        if lots:
            hdr = st.columns([3, 1, 2, 1, 0.5])
            for col, label in zip(hdr, [
                "Lottery Name", "Price",
                "Pack Number", "Box Number", ""
            ]):
                col.markdown(
                    f"<div class='col-header'>"
                    f"{label}</div>",
                    unsafe_allow_html=True
                )
            st.markdown(
                "<hr style='margin:.3rem 0;"
                "border-color:#e8eef4'>",
                unsafe_allow_html=True
            )
            for lot in lots:
                lrow = st.columns([3, 1, 2, 1, 0.5])
                with lrow[0]:
                    st.markdown(
                        f"<div class='cell-text'>"
                        f"{lot['name']}</div>",
                        unsafe_allow_html=True
                    )
                with lrow[1]:
                    st.markdown(
                        f"<div class='cell-price'>"
                        f"${lot['price']}</div>",
                        unsafe_allow_html=True
                    )
                with lrow[2]:
                    pack = lot.get(
                        "pack_number"
                    ) or "-"
                    st.markdown(
                        f"<div class='cell-muted'>"
                        f"{pack}</div>",
                        unsafe_allow_html=True
                    )
                with lrow[3]:
                    box = lot.get(
                        "box_number"
                    ) or "-"
                    st.markdown(
                        f"<div class='cell-muted'>"
                        f"{box}</div>",
                        unsafe_allow_html=True
                    )
                with lrow[4]:
                    with st.container():
                        st.markdown(
                            "<div class='del-btn'>",
                            unsafe_allow_html=True
                        )
                        if st.button(
                            "🗑️",
                            key=f"dellot_{lot['id']}",
                            help=f"Remove {lot['name']}"
                        ):
                            deactivate_lottery(
                                lot["id"]
                            )
                            st.success(
                                f"Removed "
                                f"'{lot['name']}'"
                            )
                            st.rerun()
                        st.markdown(
                            "</div>",
                            unsafe_allow_html=True
                        )
                st.markdown(
                    "<hr style='margin:.2rem 0;"
                    "border-color:#eef2f6'>",
                    unsafe_allow_html=True
                )
        else:
            st.info(
                "No lotteries added yet "
                "for this store."
            )

    with tab3:
        st.markdown(
            "<h3>Change Store PIN</h3>",
            unsafe_allow_html=True
        )
        st.markdown(
            "<p style='color:#7a9ab0;font-size:13px'>"
            "Change the PIN for your store</p>",
            unsafe_allow_html=True
        )
        pc1, pc2 = st.columns([2, 1])
        with pc1:
            new_pin = st.text_input(
                "New PIN",
                placeholder="Enter new PIN",
                max_chars=6,
                type="password"
            )
        with pc2:
            st.markdown(
                "<br>", unsafe_allow_html=True
            )
            if st.button(
                "Update PIN", type="primary"
            ):
                if new_pin and len(new_pin) >= 4:
                    update_store_pin(
                        store_id, new_pin
                    )
                    st.success(
                        "PIN updated successfully!"
                    )
                else:
                    st.error(
                        "PIN must be at least "
                        "4 digits."
                    )