"""Generate a scale-accurate A4 vector target. Regeneration only needs reportlab."""
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm

path = Path(__file__).resolve().parents[1] / "output/pdf/ClickCamera-A4.pdf"
path.parent.mkdir(parents=True, exist_ok=True)
page = canvas.Canvas(str(path), pagesize=A4, invariant=1)
page.setTitle("ClickCamera | 25 mm stereo target | A4 actual size")
page.setAuthor("ClickCamera")
page.setViewerPreference("PrintScaling", "None")
page.setFont("Helvetica-Bold", 10)
page.drawString(17.5*mm, 283*mm, "ClickCamera    /    STEREO   01")
page.setFont("Helvetica", 9)
page.drawRightString(192.5*mm, 283*mm, "A4     /     100%     /     25 mm squares     /     6 x 9 corners")
for row in range(10):
    for col in range(7):
        if (row+col) % 2 == 0:
            page.rect((17.5+25*col)*mm, (248.5-25*row)*mm, 25*mm, 25*mm, stroke=0, fill=1)
page.setLineWidth(.24*mm)
page.line(17.5*mm, 13*mm, 117.5*mm, 13*mm)
for i in range(5):
    page.line((17.5+25*i)*mm, 11.5*mm, (17.5+25*i)*mm, 14.5*mm)
page.drawRightString(192.5*mm, 12*mm, "100 mm check    /    Print at actual size")
page.showPage()
page.save()
