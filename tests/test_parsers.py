import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_KEY", "test-key")
import pytest
import app
from categorizer import field_value

# TNG receipt as iOS OCR returns it when it reads the label column first:
# the line after "Merchant" is the next label, not the payee.
TNG_COLUMNS = """-RM12.90
Successful
Transaction Type
Merchant
Wallet
Date/Time
Reference No
DuitNow QR
HEXTAR LUCKIN COFFEE
eWallet Balance
01/10/2026 13:47
2610018812"""

TNG_INLINE = """-RM7.00
Transaction Type DuitNow QR
Merchant KEDAI MAKAN AH KOW
Wallet eWallet Balance
Date/Time 06/10/2026 12:01"""

DUITNOW_TRANSFER = """DuitNow Transfer
Successful
RM 20.00
Recipient Name
LIM AH KOW
Recipient Reference
lunch
Transfer was sent to email
04/10/2026"""

MAYBANK_CARD = """Maybank VISA
-RM39.90
SALE GRAB RIDES
AP DATED 07/10/26
7 Oct 2026"""


def test_column_layout_finds_payee_not_label():
    assert app.parse_tng(TNG_COLUMNS) == ("01/10/2026", "HEXTAR LUCKIN COFFEE", 12.9)

def test_inline_layout():
    assert app.parse_tng(TNG_INLINE)[1] == "KEDAI MAKAN AH KOW"

def test_generic_label_must_start_line():
    # old regex matched "to email" in body text and saved "email"
    date, recipient, amount = app.parse_generic(DUITNOW_TRANSFER)
    assert recipient == "LIM AH KOW" and amount == 20.0 and date == "04/10/2026"

def test_maybank_sale_line():
    assert app.parse_maybank_card(MAYBANK_CARD) == ("7 Oct 2026", "GRAB RIDES", 39.9)

def test_label_only_column_gives_none():
    assert field_value("Merchant\nWallet\nDuitNow QR", app.PAYEE_LABELS) is None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app, "SHORTCUT_SECRET", "s")
    monkeypatch.setattr(app, "merchant_rules", lambda: {})
    monkeypatch.setattr(app, "llm_parse_receipt", lambda text, cats: None)
    saved = []
    monkeypatch.setattr(app, "db_insert", lambda *a, **k: saved.append(a))
    c = app.app.test_client()
    c.saved = saved
    return c

def test_unreadable_image_is_not_saved(client):
    r = client.post("/upload-from-shortcut", data={"secret": "s", "text": "Photos\nEdit\nDone"})
    assert r.status_code == 422 and client.saved == []
    assert "Nothing was saved" in r.get_json()["message"]

def test_partial_read_warns(client):
    r = client.post("/upload-from-shortcut", data={"secret": "s", "text": "Wallet\n-RM8.00\n06/10/2026"})
    body = r.get_json()
    assert r.status_code == 200 and len(client.saved) == 1
    assert "couldn't read the merchant" in body["message"]

def test_good_read_message(client):
    r = client.post("/upload-from-shortcut", data={"secret": "s", "text": TNG_COLUMNS})
    assert r.get_json()["message"].startswith("✓ RM 12.90 · HEXTAR LUCKIN COFFEE")


# Maybank-style "Transferred" screen: labels first, values after; the remark
# is the line before the date. A long receiver name wraps onto a second line.
TRANSFER_HUUTHAI = """01:40
RM 20.88
Transferred
Receiver
Remark
Date & Time
SIEW MING HUI
HuuThai
05/11/2026 01:40:19
Ad Your 11.11 shopping list is missing tickets!
Done"""

TRANSFER_WRAPPED = """15:50
RM 14.00
Transferred
Receiver
Remark
Date & Time
ISABELLE CHANG
EE LIN
Matcha
05/11/2026 15:50:24
Done"""

TRANSFER_NO_REMARK = """RM 9.00
Transferred
Receiver
Remark
Date & Time
AHMAD BIN ALI
05/11/2026 10:00:00
Done"""

TRANSFER_INLINE = """RM 9.00
Transferred
Receiver AHMAD BIN ALI
Remark nasi lemak
05/11/2026"""


def test_remark_column_layout():
    assert app.remark_value(TRANSFER_HUUTHAI) == "HuuThai"

def test_remark_with_wrapped_receiver_name():
    assert app.remark_value(TRANSFER_WRAPPED) == "Matcha"

def test_no_remark_does_not_return_receiver():
    assert app.remark_value(TRANSFER_NO_REMARK) is None

def test_remark_inline():
    assert app.remark_value(TRANSFER_INLINE) == "nasi lemak"

def test_receiver_is_payee_and_remark_sets_category(monkeypatch):
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: None)
    p = app.parse_receipt(TRANSFER_WRAPPED, {})
    assert p["recipient"] == "ISABELLE CHANG"
    assert p["remark"] == "Matcha" and p["category"] == "Food & Dining"
    assert p["method"] == "remark"

def test_remark_category_is_not_saved_as_person_rule(monkeypatch):
    saved = []
    monkeypatch.setattr(app, "save_merchant_rule", lambda *a, **k: saved.append(a))
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: {
        "merchant": "Huu Thai", "amount": 20.88, "date": "05/11/2026", "category": "Food & Dining"})
    p = app.parse_receipt(TRANSFER_HUUTHAI, {})
    assert p["category"] == "Food & Dining" and saved == []


# Touch 'n Go "Transfer to Wallet": label/value pairs, note under "Payment Details".
TNG_TRANSFER_WALLET = """19:44
Details
-RM28.50
Transaction Type
Transfer to Wallet
Transfer To
YEOW LI YAN
Payment Details
yy gift
Payment Method
eWallet Balance
Date/Time
05/11/2026 19:43:42
Status
Successful"""


def test_payment_details_is_remark():
    assert app.remark_value(TNG_TRANSFER_WALLET) == "yy gift"

def test_payment_details_inline():
    assert app.remark_value("Payment Details lunch with ah kow\n05/11/2026") == "lunch with ah kow"

def test_payment_details_empty_is_not_next_label():
    text = "Transfer To\nYEOW LI YAN\nPayment Details\nPayment Method\neWallet Balance\nDate/Time\n05/11/2026"
    assert app.remark_value(text) is None


# ── source detection ────────────────────────────────────────────────
# App screenshots seldom print the bank's name, so detection also works from
# each app's field labels.

@pytest.mark.parametrize("text,expected", [
    (TNG_COLUMNS, "TNG"),                      # was DUITNOW_GENERIC
    (TNG_INLINE, "TNG"),                       # was DUITNOW_GENERIC
    (TNG_TRANSFER_WALLET, "TNG"),              # was UNKNOWN
    (TRANSFER_HUUTHAI, "TNG"),                 # was UNKNOWN
    (TRANSFER_WRAPPED, "TNG"),
    (TRANSFER_NO_REMARK, "TNG"),
    (MAYBANK_CARD, "MAYBANK_CARD"),
    ("SALE GRAB RIDES\nAP DATED 07/10/26\nRM39.90", "MAYBANK_CARD"),   # no brand word
    ("Maybank2u\nRM 5.00\n05/11/2026", "MAYBANK_TRANSFER"),            # brand only
    ("Touch 'n Go eWallet\nRM3.00", "TNG"),
    ("ShopeePay\nPay To\nKedai A\n-RM9.90", "SHOPEE"),
    ("CIMB Clicks\nRM 10.00", "CIMB"),
    ("RHB Bank\nRM 10.00", "RHB"),
    (DUITNOW_TRANSFER, "DUITNOW_GENERIC"),     # DuitNow is shared by all banks
    ("Photos\nEdit\nDone", "UNKNOWN"),
    ("Merchant\nWallet", "UNKNOWN"),           # one stray label is not enough
])
def test_detect_source(text, expected):
    assert app.detect_source(text) == expected

def test_rhb_needs_whole_word():
    assert app.detect_source("RM 4.00 CARHBOARD SHOP") == "UNKNOWN"

def test_tng_brand_beats_maybank_funding_source():
    assert app.detect_source("TNG eWallet\nReload via Maybank\nRM50.00") == "TNG"

def test_ad_text_does_not_set_source():
    # real OCR: a "TNG eWallet Rebate" ad under a receipt from another app
    text = "CIMB Clicks\nRM 10.00\nAd Buy Now & Enjoy Up to RM150 TNG eWallet Rebate.\nDone"
    assert app.detect_source(text) == "CIMB"

def test_real_transferred_screen_with_crlf_and_ad():
    text = "\r\n".join(["23:35", "RM 31.10", "Transferred", "Receiver", "Remark", "Date & Time",
                         "SIEW MING HUI", "Godzilla", "12/11/2026 23:35:22",
                         "Ad Limited-Time Offer! Up to RM150 TNG eWallet Rebate.", "Done"])
    assert app.detect_source(text) == "TNG"


def test_ad_text_does_not_leak_into_parsed_fields(monkeypatch):
    seen = []
    monkeypatch.setattr(app, "llm_parse_receipt", lambda text, cats: seen.append(text))
    # No amount on the receipt itself: the ad's "RM150" must not become the amount,
    # and an ad line must not be read as the remark.
    text = "\n".join(["Transferred", "Receiver", "Remark", "Date & Time",
                      "SIEW MING HUI", "Godzilla", "12/11/2026 23:35:22",
                      "Ad Limited-Time Offer! Up to RM150 TNG eWallet Rebate.", "Done"])
    p = app.parse_receipt(text, {})
    assert p["amount"] in (None, 0)
    assert all("Rebate" not in t and "RM150" not in t for t in seen)

def test_transfer_remark_beats_person_rule(monkeypatch):
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: None)
    rules = {"ISABELLE CHANG": {"merchant": None, "category": "Entertainment"}}
    p = app.parse_receipt(TRANSFER_WRAPPED, rules)      # remark "Matcha"
    assert p["category"] == "Food & Dining" and p["method"] == "remark"

def test_transfer_without_useful_remark_uses_person_rule(monkeypatch):
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: None)
    rules = {"AHMAD BIN ALI": {"merchant": None, "category": "Entertainment"}}
    text = TRANSFER_INLINE.replace("nasi lemak", "thanks")
    p = app.parse_receipt(text, rules)
    assert p["category"] == "Entertainment" and p["method"] == "learned"

def test_learned_remark_rule_for_transfer(monkeypatch):
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: None)
    rules = {"ALDEN LIM WEN JIE": {"merchant": None, "category": "Utilities"},
             "SNOOKER": {"merchant": None, "category": "Entertainment"}}
    text = "RM 9.10\nTransferred\nReceiver\nRemark\nDate & Time\nALDEN LIM WEN JIE\nSnooker\n18/11/2026 16:07:59\nDone"
    assert app.parse_receipt(text, rules)["category"] == "Entertainment"

def test_shop_payment_keeps_shop_category_over_payment_details(monkeypatch):
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: None)
    rules = {"IMBI ROAD PORK NOODLES": {"merchant": None, "category": "Food & Dining"}}
    text = ("-RM16.80\nTransaction Type\nDuitNow QR TNGD\nMerchant\nImbi Road Pork Noodles\n"
            "Payment Details\nCard Reload\nPayment Method\neWallet Balance\nDate/Time\n13/11/2026 16:20:02")
    p = app.parse_receipt(text, rules)
    assert p["category"] == "Food & Dining" and p["method"] == "learned"


# ── real Maybank "Scan and Pay" receipt + TNG transfer with wrapped name ──
MAYBANK_SCAN_PAY = "\r\n".join([
    "00:08 1", "Share Receipt", "Maybank", "Scan and Pay", "Successful", "Reference ID",
    "QR73798265", "15 Nov 2026, 12:07 AM", "Merchant Name", "MASA-QR", "Amount", "RM 14.00",
    "Note: This receipt is computer generated and no", "signature is required.",
    "Malayan Banking Berhad (Co. Reg. : 196001000142)"])

def test_footer_note_is_not_a_remark():
    assert app.remark_value(MAYBANK_SCAN_PAY) is None

def test_maybank_scan_and_pay_parses(monkeypatch):
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: None)
    p = app.parse_receipt(MAYBANK_SCAN_PAY, {})
    assert (p["source"], p["recipient"], p["amount"]) == ("MAYBANK_TRANSFER", "MASA-QR", 14.0)
    assert p["remark"] is None

def test_maybank_receipt_with_header_cropped():
    cropped = "\n".join(MAYBANK_SCAN_PAY.split("\r\n")[3:])   # no brand word, no title
    assert app.detect_source(cropped) == "MAYBANK_TRANSFER"

def test_one_maybank_label_is_not_enough():
    assert app.detect_source("Reference ID\nQR1") == "UNKNOWN"

def test_mcflurry_remark_sets_food_category(monkeypatch):
    monkeypatch.setattr(app, "llm_parse_receipt", lambda *a, **k: None)
    text = "RM 3.85\nTransferred\nReceiver\nRemark\nDate & Time\nJOHAN WOON BIN\nMcFlurry\n15/11/2026 00:22:47"
    p = app.parse_receipt(text, {})
    assert p["remark"] == "McFlurry" and p["category"] == "Food & Dining"
