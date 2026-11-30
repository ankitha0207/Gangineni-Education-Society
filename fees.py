"""Fee-limit helpers and the sequential registration-code issuer (shared by the admission and billing modules).
Money is stored as whole paise (integers) so that comparisons are exact."""
import re
from decimal import Decimal, InvalidOperation

REG_PREFIX = "27BSCAG"
MAX_FEE_PAISE = 100_000_000 * 100            # Rs 10 crore: a sanity ceiling, not a business rule


def parse_amount(text):
    """'45000' / '45,000.50' -> paise.  Returns (paise, error)."""
    t = (text or "").replace(",", "").replace("₹", "").strip()
    if not t:
        return None, "Enter the amount."
    if not re.fullmatch(r"\d{1,10}(\.\d{1,2})?", t):
        return None, "Enter a valid amount in rupees (digits only, up to 2 decimals)."
    try:
        paise = int((Decimal(t) * 100).to_integral_value())
    except InvalidOperation:
        return None, "Enter a valid amount in rupees."
    if paise > MAX_FEE_PAISE:
        return None, "That amount is too large."
    return paise, None


def inr(paise):
    if paise is None:
        return "—"
    r, p = divmod(int(paise), 100)
    s = f"{r:,}"
    return f"₹{s}" + (f".{p:02d}" if p else "")


def get_limits(db):
    """(min_paise, max_paise) or None if Admin has not configured them."""
    rows = {r[0]: r[1] for r in db.execute("SELECT key,value FROM app_settings WHERE key IN('fee_min_paise','fee_max_paise')")}
    try:
        return int(rows["fee_min_paise"]), int(rows["fee_max_paise"])
    except (KeyError, ValueError, TypeError):
        return None


def next_registration_code(db, batch_id=None):
    """Atomically take a registration number inside the admission write transaction."""
    if batch_id is not None:
        updated = db.execute(
            "UPDATE academic_batches SET last_no=last_no+1 WHERE id=? AND active=1",
            (batch_id,))
        if updated.rowcount != 1:
            raise ValueError("The selected academic batch is not active.")
        start_year, suffix, n = db.execute(
            "SELECT start_year,code_suffix,last_no FROM academic_batches WHERE id=?",
            (batch_id,)).fetchone()
        return f"{start_year % 100:02d}{suffix}{n:03d}"

    # Keep the original API behavior for callers that do not provide a batch.
    db.execute("UPDATE reg_counter SET last_no = last_no + 1 WHERE id = 1")
    n = db.execute("SELECT last_no FROM reg_counter WHERE id = 1").fetchone()[0]
    return f"{REG_PREFIX}{n:03d}"
