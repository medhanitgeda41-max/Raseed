"""Pure Python deterministic computation, ledger reconciliation, and transaction credit tracking."""
from database.request_cache import request_cached
from datetime import date
from pathlib import Path
from typing import Dict, Any, List, Optional
from database.connection import get_db_connection, get_or_create_default_business
from guards.deadline_engine import calculate_credit_expiry


def rebuild_credit_ledger(
    business_id: Optional[int] = None,
    db_path: Optional[Path] = None,
    current_date: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """Recompute credit ledger per tax period using verified inputs and declared outputs for a business.
    
    If business makes exempt supplies, applies partial recovery apportionment %.
    Cross-checks with filed Form 201 VAT returns and reports variance.
    Updates the credit_ledger SQLite table atomically.
    """
    conn = get_db_connection(db_path=db_path, readonly=False)
    biz_id = business_id or get_or_create_default_business(db_path=db_path)
    now = current_date or date.today()

    try:
        cursor = conn.cursor()

        # Check apportionment percentage from business profile
        cursor.execute(
            "SELECT makes_exempt_supplies, apportionment_percentage FROM business_profile WHERE business_id = ? LIMIT 1;",
            (biz_id,),
        )
        prof = cursor.fetchone()
        apportionment_ratio = 1.0
        if prof and prof["makes_exempt_supplies"]:
            apportionment_ratio = float(prof["apportionment_percentage"]) / 100.0

        # Fetch all filed VAT Returns for this business
        cursor.execute("SELECT * FROM vat_returns WHERE business_id = ? ORDER BY period_end ASC;", (biz_id,))
        returns = cursor.fetchall()

        updated_rows: List[Dict[str, Any]] = []

        with conn:
            for ret in returns:
                period_code = ret["period"]
                period_start = ret["period_start"]
                period_end = ret["period_end"]
                output_vat = float(ret["output_tax"])
                declared_input_vat = float(ret["input_tax"])

                # Sum ONLY purchase invoices that are VALID and within this period for this business
                # Accounts for credit notes reducing input tax and reverse-charge/import supplies
                cursor.execute(
                    """
                    SELECT COALESCE(SUM(
                        CASE 
                            WHEN description_lines LIKE '%credit note%' OR description_lines LIKE '%credit-note%' OR description_lines LIKE '%cr note%' OR taxable_amount < 0
                            THEN -ABS(vat_amount)
                            ELSE vat_amount
                        END
                    ), 0.0) as verified_input
                    FROM invoices
                    WHERE business_id = ?
                      AND direction = 'purchase'
                      AND eligibility_status = 'VALID'
                      AND date >= ? AND date <= ?;
                    """,
                    (biz_id, period_start, period_end),
                )
                raw_verified_input = round(float(cursor.fetchone()["verified_input"]), 2)
                # Apply partial recovery apportionment if applicable
                verified_input = round(raw_verified_input * apportionment_ratio, 2)

                # Net excess recoverable VAT credit (only when verified_input > output_vat)
                net_position = round(verified_input - output_vat, 2)
                net_excess = net_position if net_position > 0 else 0.0

                # Compute statutory expiry
                period_end_d = date.fromisoformat(period_end)
                deadline = calculate_credit_expiry(
                    period_code=period_code,
                    period_end_date=period_end_d,
                    current_date=now,
                )

                # Upsert into credit_ledger
                cursor.execute(
                    """
                    INSERT INTO credit_ledger (
                        business_id, period_code, period_end_date, output_tax_aed,
                        verified_input_tax_aed, net_excess_aed, expiry_date,
                        transitional_deadline_applicable, days_remaining, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(business_id, period_code) DO UPDATE SET
                        output_tax_aed = excluded.output_tax_aed,
                        verified_input_tax_aed = excluded.verified_input_tax_aed,
                        net_excess_aed = excluded.net_excess_aed,
                        expiry_date = excluded.expiry_date,
                        transitional_deadline_applicable = excluded.transitional_deadline_applicable,
                        days_remaining = excluded.days_remaining,
                        status = excluded.status,
                        updated_at = CURRENT_TIMESTAMP;
                    """,
                    (
                        biz_id,
                        period_code,
                        period_end,
                        output_vat,
                        verified_input,
                        net_excess,
                        deadline.effective_expiry_date.isoformat(),
                        1 if deadline.is_transitional else 0,
                        deadline.days_remaining,
                        deadline.status,
                    ),
                )

                row_dict = {
                    "business_id": biz_id,
                    "period_code": period_code,
                    "period_end_date": period_end,
                    "output_vat": output_vat,
                    "declared_input_vat": declared_input_vat,
                    "verified_input_vat": verified_input,
                    "apportionment_applied": apportionment_ratio < 1.0,
                    "net_excess": net_excess,
                    "expiry_date": deadline.effective_expiry_date.isoformat(),
                    "days_remaining": deadline.days_remaining,
                    "status": deadline.status,
                    "discrepancy_with_return": round(declared_input_vat - verified_input, 2),
                }
                updated_rows.append(row_dict)

        return updated_rows
    finally:
        conn.close()


def allocate_credit(
    credit_ledger_entry_id: int,
    allocation_type: str,
    allocated_amount: float,
    allocation_ref: str,
    business_id: Optional[int] = None,
    target_period_code: Optional[str] = None,
    refund_record_id: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Allocate a portion or all of a transaction credit to carry-forward or refund.
    
    Guarantees Anti-Double Counting:
    1. Allocation_ref is globally unique in SQLite.
    2. Allocated amount cannot exceed remaining_balance.
    3. Transactionally reduces remaining_balance and updates status.
    """
    if allocated_amount <= 0:
        raise ValueError(f"Allocated amount must be positive. Received: {allocated_amount}")

    conn = get_db_connection(db_path=db_path, readonly=False)
    biz_id = business_id or get_or_create_default_business(db_path=db_path)

    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, remaining_balance, eligible_recoverable_vat, credit_used, refunds_requested
                FROM credit_ledger_entries
                WHERE id = ? AND business_id = ?;
                """,
                (credit_ledger_entry_id, biz_id),
            )
            entry = cursor.fetchone()
            if not entry:
                raise ValueError(f"Credit entry #{credit_ledger_entry_id} not found for business #{biz_id}.")

            rem_balance = round(float(entry["remaining_balance"]), 2)
            alloc_amt = round(float(allocated_amount), 2)

            if alloc_amt > rem_balance:
                raise ValueError(
                    f"Double counting prevented: Cannot allocate {alloc_amt} AED from credit #{credit_ledger_entry_id}; "
                    f"only {rem_balance} AED remaining balance is available."
                )

            # Insert allocation (Enforces UNIQUE allocation_ref constraint)
            cursor.execute(
                """
                INSERT INTO credit_allocations (
                    business_id, credit_ledger_entry_id, allocation_type,
                    allocated_amount, target_period_code, refund_record_id, allocation_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    biz_id,
                    credit_ledger_entry_id,
                    allocation_type,
                    alloc_amt,
                    target_period_code,
                    refund_record_id,
                    allocation_ref,
                ),
            )

            new_balance = round(rem_balance - alloc_amt, 2)
            new_status = "USED" if new_balance == 0.0 else "ACTIVE"

            cursor.execute(
                """
                UPDATE credit_ledger_entries
                SET remaining_balance = ?,
                    credit_used = credit_used + ?,
                    status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?;
                """,
                (new_balance, alloc_amt, new_status, credit_ledger_entry_id),
            )

            return {
                "allocation_ref": allocation_ref,
                "credit_ledger_entry_id": credit_ledger_entry_id,
                "allocated_amount": alloc_amt,
                "remaining_balance": new_balance,
                "status": new_status,
            }
    finally:
        conn.close()


def reconcile_invoices_with_ledger(
    business_id: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Reconcile purchase invoices against General Ledger entries for a business."""
    conn = get_db_connection(db_path=db_path, readonly=False)
    biz_id = business_id or get_or_create_default_business(db_path=db_path)
    try:
        cursor = conn.cursor()

        # Find total GL debit entries on VAT accounts
        cursor.execute("SELECT COALESCE(SUM(debit_aed), 0.0) as gl_vat_total FROM ledger_entries WHERE business_id = ?;", (biz_id,))
        gl_total = round(float(cursor.fetchone()["gl_vat_total"]), 2)

        # Find total verified invoices
        cursor.execute(
            """
            SELECT COALESCE(SUM(vat_amount), 0.0) as inv_vat_total 
            FROM invoices WHERE business_id = ? AND direction = 'purchase' AND eligibility_status = 'VALID';
            """,
            (biz_id,),
        )
        inv_total = round(float(cursor.fetchone()["inv_vat_total"]), 2)

        diff = round(gl_total - inv_total, 2)
        is_reconciled = abs(diff) <= 0.05

        return {
            "business_id": biz_id,
            "gl_vat_debit_total_aed": gl_total,
            "invoice_vat_verified_total_aed": inv_total,
            "reconciliation_variance_aed": diff,
            "is_reconciled": is_reconciled,
        }
    finally:
        conn.close()


def detect_missing_documents(
    business_id: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Detect discrepancies and missing records for a business."""
    conn = get_db_connection(db_path=db_path, readonly=False)
    biz_id = business_id or get_or_create_default_business(db_path=db_path)
    try:
        cursor = conn.cursor()

        # 1. Unreviewed invoices
        cursor.execute(
            """
            SELECT id, invoice_number, supplier_name, vat_amount, eligibility_status, eligibility_reason
            FROM invoices WHERE business_id = ? AND eligibility_status IN ('NEEDS_REVIEW', 'DUPLICATE');
            """,
            (biz_id,),
        )
        unreviewed = [dict(r) for r in cursor.fetchall()]

        # 2. Open document requests
        cursor.execute("SELECT * FROM document_requests WHERE business_id = ? AND status = 'OPEN';", (biz_id,))
        open_requests = [dict(r) for r in cursor.fetchall()]

        # 3. GL entries unreconciled
        cursor.execute("SELECT * FROM ledger_entries WHERE business_id = ? AND reconciled_invoice_id IS NULL AND debit_aed > 0;", (biz_id,))
        unreconciled_gl = [dict(r) for r in cursor.fetchall()]

        return {
            "business_id": biz_id,
            "unreviewed_invoices": unreviewed,
            "unreviewed_invoices_count": len(unreviewed),
            "open_document_requests": open_requests,
            "unreconciled_gl_entries": unreconciled_gl,
        }
    finally:
        conn.close()


def recalculate_credit_ledger_from_scratch(
    business_id: Optional[int] = None,
    db_path: Optional[Path] = None,
    current_date: Optional[date] = None,
) -> Dict[str, Any]:
    """Recalculate credit ledger completely from raw invoices and transactions,
    then verify whether the results match the stored credit_ledger table.
    
    Guarantees deterministic Python mathematical reproduction.
    Returns diagnostic breakdown with 'matches_stored' boolean.
    """
    conn = get_db_connection(db_path=db_path, readonly=True)
    biz_id = business_id or get_or_create_default_business(db_path=db_path)
    now = current_date or date.today()

    try:
        cursor = conn.cursor()

        # Check apportionment percentage
        cursor.execute(
            "SELECT makes_exempt_supplies, apportionment_percentage FROM business_profile WHERE business_id = ? LIMIT 1;",
            (biz_id,),
        )
        prof = cursor.fetchone()
        apportionment_ratio = 1.0
        if prof and prof["makes_exempt_supplies"]:
            apportionment_ratio = float(prof["apportionment_percentage"]) / 100.0

        # Discover all periods from vat_returns
        cursor.execute("SELECT * FROM vat_returns WHERE business_id = ? ORDER BY period_end ASC;", (biz_id,))
        returns = cursor.fetchall()

        period_results: List[Dict[str, Any]] = []
        all_match = True
        total_calculated_excess = 0.0
        total_stored_excess = 0.0

        for ret in returns:
            period_code = ret["period"]
            period_start = ret["period_start"]
            period_end = ret["period_end"]
            declared_output_vat = float(ret["output_tax"])
            declared_input_vat = float(ret["input_tax"])

            # 1. Calculate input tax from scratch (strictly VALID invoices, credit notes reduce input)
            cursor.execute(
                """
                SELECT COALESCE(SUM(
                    CASE 
                        WHEN description_lines LIKE '%credit note%' OR description_lines LIKE '%credit-note%' OR description_lines LIKE '%cr note%' OR taxable_amount < 0
                        THEN -ABS(vat_amount)
                        ELSE vat_amount
                    END
                ), 0.0) as raw_input
                FROM invoices
                WHERE business_id = ?
                  AND direction = 'purchase'
                  AND eligibility_status = 'VALID'
                  AND date >= ? AND date <= ?;
                """,
                (biz_id, period_start, period_end),
            )
            raw_input = round(float(cursor.fetchone()["raw_input"]), 2)
            calc_verified_input = round(raw_input * apportionment_ratio, 2)

            # 2. Output tax from return or sales invoices
            cursor.execute(
                """
                SELECT COALESCE(SUM(
                    CASE 
                        WHEN description_lines LIKE '%credit note%' OR description_lines LIKE '%credit-note%' OR description_lines LIKE '%cr note%' OR taxable_amount < 0
                        THEN -ABS(vat_amount)
                        ELSE vat_amount
                    END
                ), 0.0) as sales_vat
                FROM invoices
                WHERE business_id = ?
                  AND direction = 'sales'
                  AND date >= ? AND date <= ?;
                """,
                (biz_id, period_start, period_end),
            )
            sales_vat = round(float(cursor.fetchone()["sales_vat"]), 2)
            calc_output_vat = declared_output_vat if declared_output_vat > 0 else sales_vat

            # 3. Calculated Net Excess Credit
            calc_net_excess = round(max(0.0, calc_verified_input - calc_output_vat), 2)
            total_calculated_excess += calc_net_excess

            # 4. Check against stored credit_ledger entry
            cursor.execute(
                "SELECT * FROM credit_ledger WHERE business_id = ? AND period_code = ?;",
                (biz_id, period_code),
            )
            stored = cursor.fetchone()
            stored_net_excess = round(float(stored["net_excess_aed"]), 2) if stored else 0.0
            total_stored_excess += stored_net_excess

            diff = round(abs(calc_net_excess - stored_net_excess), 2)
            period_matches = (diff <= 0.05) if stored else False
            if not period_matches:
                all_match = False

            period_end_d = date.fromisoformat(period_end)
            deadline = calculate_credit_expiry(period_code, period_end_d, now)

            period_results.append({
                "period_code": period_code,
                "calc_verified_input_aed": calc_verified_input,
                "calc_output_aed": calc_output_vat,
                "calc_net_excess_aed": calc_net_excess,
                "stored_net_excess_aed": stored_net_excess,
                "matches_stored": period_matches,
                "expiry_date": deadline.effective_expiry_date.isoformat(),
                "status": deadline.status,
            })

        return {
            "business_id": biz_id,
            "matches_stored": all_match and len(period_results) > 0,
            "periods": period_results,
            "total_calculated_excess_aed": round(total_calculated_excess, 2),
            "total_stored_excess_aed": round(total_stored_excess, 2),
            "apportionment_ratio_applied": apportionment_ratio,
        }
    finally:
        conn.close()


@request_cached
def reconcile_4_way(
    business_id: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Perform comprehensive 4-way reconciliation across:
    1. Invoice registers (invoices table)
    2. General Ledger VAT accounts (ledger_entries table)
    3. Filed VAT returns (vat_returns table)
    4. Credit ledger (credit_ledger table)

    Discrepancies are categorized with specific statutory causes:
    - missing_invoice: entry in GL/return without corresponding tax invoice
    - duplicate: duplicate invoice or GL voucher
    - classification_difference: rate/eligibility mismatch (e.g. entertainment claimed)
    - timing_difference: transaction date falls outside the filing period
    - unrecorded_credit_note: credit note missing from either registers or GL
    """
    conn = get_db_connection(db_path=db_path, readonly=True)
    biz_id = business_id or get_or_create_default_business(db_path=db_path)

    discrepancies: List[Dict[str, Any]] = []

    try:
        cursor = conn.cursor()

        # ------------------------------------------------------------------
        # 1. DUPLICATE CHECK (Invoices & GL entries)
        # ------------------------------------------------------------------
        cursor.execute(
            """
            SELECT id, invoice_number, supplier_name, vat_amount, date
            FROM invoices
            WHERE business_id = ? AND eligibility_status = 'DUPLICATE';
            """,
            (biz_id,),
        )
        for dup in cursor.fetchall():
            discrepancies.append({
                "cause": "duplicate",
                "source_pair": "Invoices Register",
                "reference": dup["invoice_number"],
                "period_code": None,
                "amount_aed": float(dup["vat_amount"]),
                "description": f"Duplicate invoice detected: {dup['invoice_number']} from {dup['supplier_name']} dated {dup['date']}",
            })

        # ------------------------------------------------------------------
        # 2. MISSING INVOICE CHECK (GL vs Invoices & Returns vs Invoices)
        # ------------------------------------------------------------------
        # GL debit entries with no linked invoice
        cursor.execute(
            """
            SELECT id, entry_date, account_code, description, debit_aed
            FROM ledger_entries
            WHERE business_id = ? AND debit_aed > 0 AND reconciled_invoice_id IS NULL;
            """,
            (biz_id,),
        )
        for gl_entry in cursor.fetchall():
            discrepancies.append({
                "cause": "missing_invoice",
                "source_pair": "GL <-> Invoices Register",
                "reference": gl_entry["account_code"],
                "period_code": None,
                "amount_aed": float(gl_entry["debit_aed"]),
                "description": f"General Ledger VAT debit of {gl_entry['debit_aed']} AED ('{gl_entry['description']}') has no matching tax invoice",
            })

        # Returns claiming more input tax than verified in registers
        cursor.execute("SELECT * FROM vat_returns WHERE business_id = ?;", (biz_id,))
        returns = cursor.fetchall()
        for ret in returns:
            p_start, p_end = ret["period_start"], ret["period_end"]
            cursor.execute(
                """
                SELECT COALESCE(SUM(vat_amount), 0.0) as verified_tax
                FROM invoices
                WHERE business_id = ? AND direction = 'purchase'
                  AND eligibility_status = 'VALID'
                  AND date >= ? AND date <= ?;
                """,
                (biz_id, p_start, p_end),
            )
            v_tax = round(float(cursor.fetchone()["verified_tax"]), 2)
            ret_input = round(float(ret["input_tax"]), 2)
            if ret_input > v_tax + 0.05:
                diff = round(ret_input - v_tax, 2)
                discrepancies.append({
                    "cause": "missing_invoice",
                    "source_pair": "VAT Return <-> Invoices Register",
                    "reference": ret["period"],
                    "period_code": ret["period"],
                    "amount_aed": diff,
                    "description": f"Form 201 return claims {ret_input} AED input tax, exceeding verified register by {diff} AED (missing supporting invoices)",
                })

        # ------------------------------------------------------------------
        # 3. CLASSIFICATION DIFFERENCE CHECK
        # ------------------------------------------------------------------
        cursor.execute(
            """
            SELECT id, invoice_number, description_lines, vat_amount, eligibility_status, eligibility_reason
            FROM invoices
            WHERE business_id = ? AND eligibility_status IN ('INELIGIBLE', 'NEEDS_REVIEW');
            """,
            (biz_id,),
        )
        for blocked in cursor.fetchall():
            discrepancies.append({
                "cause": "classification_difference",
                "source_pair": "Invoices Register <-> Eligibility Rules",
                "reference": blocked["invoice_number"],
                "period_code": None,
                "amount_aed": float(blocked["vat_amount"]),
                "description": f"Invoice {blocked['invoice_number']} ({blocked['description_lines']}): {blocked['eligibility_reason']}",
            })

        # ------------------------------------------------------------------
        # 4. TIMING DIFFERENCE CHECK
        # ------------------------------------------------------------------
        # Invoices dated outside any filed tax return period
        cursor.execute(
            """
            SELECT id, invoice_number, date, vat_amount
            FROM invoices
            WHERE business_id = ?
              AND date NOT IN (
                  SELECT inv.date FROM invoices inv
                  JOIN vat_returns vr ON inv.business_id = vr.business_id
                  WHERE inv.date >= vr.period_start AND inv.date <= vr.period_end
              );
            """,
            (biz_id,),
        )
        for timing in cursor.fetchall():
            discrepancies.append({
                "cause": "timing_difference",
                "source_pair": "Invoices Register <-> Tax Periods",
                "reference": timing["invoice_number"],
                "period_code": None,
                "amount_aed": float(timing["vat_amount"]),
                "description": f"Invoice {timing['invoice_number']} dated {timing['date']} falls outside all filed tax periods (timing mismatch)",
            })

        # ------------------------------------------------------------------
        # 5. UNRECORDED CREDIT NOTE CHECK
        # ------------------------------------------------------------------
        cursor.execute(
            """
            SELECT id, entry_date, account_code, description, credit_aed
            FROM ledger_entries
            WHERE business_id = ? AND credit_aed > 0
              AND (description LIKE '%credit note%' OR description LIKE '%cr note%' OR description LIKE '%cn-%');
            """,
            (biz_id,),
        )
        for gl_cn in cursor.fetchall():
            # Check if matching credit note exists in invoices
            cursor.execute(
                """
                SELECT COUNT(*) as cnt FROM invoices
                WHERE business_id = ?
                  AND (description_lines LIKE '%credit note%' OR description_lines LIKE '%cr note%' OR taxable_amount < 0);
                """,
                (biz_id,),
            )
            if cursor.fetchone()["cnt"] == 0:
                discrepancies.append({
                    "cause": "unrecorded_credit_note",
                    "source_pair": "GL <-> Invoices Register",
                    "reference": gl_cn["account_code"],
                    "period_code": None,
                    "amount_aed": float(gl_cn["credit_aed"]),
                    "description": f"General Ledger records VAT credit '{gl_cn['description']}' ({gl_cn['credit_aed']} AED), but no corresponding credit note in purchase register",
                })

        # ------------------------------------------------------------------
        # TOTALS COMPUTATION
        # ------------------------------------------------------------------
        cursor.execute("SELECT COALESCE(SUM(vat_amount), 0.0) as s FROM invoices WHERE business_id = ? AND direction = 'purchase';", (biz_id,))
        inv_purch = round(float(cursor.fetchone()["s"]), 2)

        cursor.execute("SELECT COALESCE(SUM(vat_amount), 0.0) as s FROM invoices WHERE business_id = ? AND direction = 'sales';", (biz_id,))
        inv_sales = round(float(cursor.fetchone()["s"]), 2)

        cursor.execute("SELECT COALESCE(SUM(debit_aed), 0.0) as s FROM ledger_entries WHERE business_id = ?;", (biz_id,))
        gl_input = round(float(cursor.fetchone()["s"]), 2)

        cursor.execute("SELECT COALESCE(SUM(credit_aed), 0.0) as s FROM ledger_entries WHERE business_id = ?;", (biz_id,))
        gl_output = round(float(cursor.fetchone()["s"]), 2)

        cursor.execute("SELECT COALESCE(SUM(input_tax), 0.0) as s FROM vat_returns WHERE business_id = ?;", (biz_id,))
        ret_input_tot = round(float(cursor.fetchone()["s"]), 2)

        cursor.execute("SELECT COALESCE(SUM(output_tax), 0.0) as s FROM vat_returns WHERE business_id = ?;", (biz_id,))
        ret_output_tot = round(float(cursor.fetchone()["s"]), 2)

        cursor.execute("SELECT COALESCE(SUM(net_excess_aed), 0.0) as s FROM credit_ledger WHERE business_id = ?;", (biz_id,))
        credit_excess_tot = round(float(cursor.fetchone()["s"]), 2)

        counts: Dict[str, int] = {
            "missing_invoice": sum(1 for d in discrepancies if d["cause"] == "missing_invoice"),
            "duplicate": sum(1 for d in discrepancies if d["cause"] == "duplicate"),
            "classification_difference": sum(1 for d in discrepancies if d["cause"] == "classification_difference"),
            "timing_difference": sum(1 for d in discrepancies if d["cause"] == "timing_difference"),
            "unrecorded_credit_note": sum(1 for d in discrepancies if d["cause"] == "unrecorded_credit_note"),
        }

        return {
            "business_id": biz_id,
            "reconciled": len(discrepancies) == 0,
            "discrepancies_count": len(discrepancies),
            "discrepancy_counts_by_cause": counts,
            "discrepancies": discrepancies,
            "totals": {
                "invoices_purchase_vat_aed": inv_purch,
                "invoices_sales_vat_aed": inv_sales,
                "gl_input_vat_debit_aed": gl_input,
                "gl_output_vat_credit_aed": gl_output,
                "returns_input_vat_aed": ret_input_tot,
                "returns_output_tax_aed": ret_output_tot,
                "credit_ledger_excess_aed": credit_excess_tot,
            },
        }
    finally:
        conn.close()
