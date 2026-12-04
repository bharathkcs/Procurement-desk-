"""BR-10 vendor label. Identical to the dataset's answer-key rule; checked 100%
on datasets/vendor_risk/vendors.csv. The label never comes from ML."""
from __future__ import annotations

REASON_TEXT = {
    "DEBARRED": "Vendor appears on a debarment list",
    "GST_CANCELLED": "GST registration is cancelled",
    "COMPANY_STRUCK_OFF": "Company is struck off the register",
    "BANK_NAME_MISMATCH": "Bank account holder name does not match the legal name",
    "FRAUD_CASE_ON_RECORD": "A court case alleging cheating is on record",      # BR-11: never the word f-r-a-u-d in text
    "CERTIFICATE_NOT_FOUND_AT_ISSUER": "A claimed certificate was not found at the issuer",
    "COMPANY_UNDER_12_MONTHS": "Company registered less than 12 months ago",
    "DOMAIN_UNDER_180_DAYS": "Website/email domain is less than 180 days old",
    "FREE_WEBMAIL": "Uses a free webmail address instead of a company domain",
    "RESIDENTIAL_ADDRESS": "Registered address is residential",
    "PDF_EDITED_AFTER_SIGNING": "Bid PDF was modified after its creation/signing date",
    "PRICE_FAR_BELOW_PEERS": "Price is 35% or more below the other bids",
    "INSUFFICIENT_PUBLIC_DATA": "Not enough checks could be completed",
    "ALL_CORE_CHECKS_PASSED": "All core checks passed",
}
HARD = {"DEBARRED", "GST_CANCELLED", "COMPANY_STRUCK_OFF", "BANK_NAME_MISMATCH", "FRAUD_CASE_ON_RECORD", "CERTIFICATE_NOT_FOUND_AT_ISSUER"}


def vendor_label(r: dict) -> tuple[str, list[str]]:
    hard, soft = [], []
    if r["on_debarment_list"] == 1: hard.append("DEBARRED")
    if r["gst_status"] == "cancelled": hard.append("GST_CANCELLED")
    if r["company_status"] == "struck_off": hard.append("COMPANY_STRUCK_OFF")
    if r["bank_name_mismatch"] == 1: hard.append("BANK_NAME_MISMATCH")
    if r["fraud_court_cases"] >= 1: hard.append("FRAUD_CASE_ON_RECORD")
    if r["certificates_claimed"] > 0 and r["certificates_checked"] == r["certificates_claimed"] \
            and r["certificates_verified"] < r["certificates_claimed"]:
        hard.append("CERTIFICATE_NOT_FOUND_AT_ISSUER")
    if 0 <= r["company_age_months"] < 12: soft.append("COMPANY_UNDER_12_MONTHS")
    if 0 <= r["domain_age_days"] < 180: soft.append("DOMAIN_UNDER_180_DAYS")
    if r["email_domain_type"] == "free_webmail": soft.append("FREE_WEBMAIL")
    if r["address_type"] == "residential": soft.append("RESIDENTIAL_ADDRESS")
    if r["pdf_metadata_edited"] == 1: soft.append("PDF_EDITED_AFTER_SIGNING")
    if r["price_deviation_pct"] <= -35: soft.append("PRICE_FAR_BELOW_PEERS")
    if hard or len(soft) >= 2:
        return "HIGH_RISK", hard + soft
    if r["checks_completed_pct"] < 60 or (r["gst_status"] == "not_provided" and r["company_status"] == "not_provided"):
        return "UNVERIFIED", soft + ["INSUFFICIENT_PUBLIC_DATA"]
    return "VERIFIED", soft if soft else ["ALL_CORE_CHECKS_PASSED"]


# AC-07.1: the dataset's code name is translated before anything leaves the service.
OUTPUT_CODE = {"FRAUD_CASE_ON_RECORD": "CHEATING_CASE_ON_RECORD"}
REASON_TEXT["CHEATING_CASE_ON_RECORD"] = REASON_TEXT["FRAUD_CASE_ON_RECORD"]
HARD.add("CHEATING_CASE_ON_RECORD")
