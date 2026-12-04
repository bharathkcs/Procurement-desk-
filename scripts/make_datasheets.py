"""Synthetic datasheet library for A8 demos/tests. All products are fictional and marked (synthetic)."""
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parents[1] / "sample_docs" / "datasheets"
SHEETS = {
    "datasheet_MX17_synthetic.pdf": ("Northwind Electric (synthetic)", "MetalClad MX-17 (synthetic)", "switchgear",
        ["Rated voltage: 17.5 kV", "Short-circuit withstand: 31.5 kA for 3 s", "Main bus continuous current: 2000 A",
         "Enclosure: IP4X", "Ambient temperature rating: 55 C", "Type test: IEC 62271-200, certificate TT-MX17-001 available"]),
    "datasheet_KX12_synthetic.pdf": ("Contoso Power (synthetic)", "Compact KX-12 (synthetic)", "switchgear",
        ["Rated voltage: 12 kV", "Short-circuit withstand: 25 kA for 3 s", "Main bus continuous current: 1250 A",
         "Enclosure: IP54", "Ambient temperature rating: 50 C", "Type test: IEC 62271-200, certificate TT-KX12-009 available"]),
    "datasheet_AV15_synthetic.pdf": ("Fabrikam Switchgear (synthetic)", "ArcVault AV-15 (synthetic)", "switchgear",
        ["Rated voltage: 15 kV", "Short-circuit withstand: 25 kA for 2 s", "Main bus continuous current: 1200 A",
         "Enclosure: IP42", "Ambient temperature rating: 50 C", "Type test: IEEE C37.20.2, report AV15-TR-3 available"]),
    "datasheet_PT2500_synthetic.pdf": ("Litware Transformers (synthetic)", "PadMount PT-2500 (synthetic)", "transformer",
        ["Rated power: 2500 kVA", "Primary voltage: 15 kV", "Enclosure: IP54"]),
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for fn, (mfr, prod, cat, lines) in SHEETS.items():
        c = canvas.Canvas(str(OUT / fn), pagesize=A4)
        c.setFont("Helvetica", 7)
        c.drawString(40, 815, "SYNTHETIC DEMO DOCUMENT - fictional company and product")
        c.setFont("Helvetica-Bold", 13)
        c.drawString(60, 780, f"Product datasheet - {prod}")
        c.setFont("Helvetica", 11)
        c.drawString(60, 760, f"Manufacturer: {mfr}")
        c.drawString(60, 744, f"Category: {cat}")
        y = 715
        for ln in lines:
            c.drawString(60, y, ln)
            y -= 18
        c.save()
    print(f"wrote {len(SHEETS)} datasheets to {OUT}")


if __name__ == "__main__":
    main()
