"""Generate synthetic, non-sensitive #174 acceptance fixtures (no remote resources)."""

import argparse
from pathlib import Path


def make_samples(destination):
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    font = ImageFont.truetype(font_path, 42)
    small = ImageFont.truetype(font_path, 30)
    table = Image.new("RGB", (1200, 650), "white")
    draw = ImageDraw.Draw(table)
    draw.text((75, 40), "Synthetic latency experiment", font=font, fill="black")
    for y in (140, 270, 400, 530):
        draw.line((60, y, 1140, y), fill="black", width=4)
    for x in (60, 600, 1140):
        draw.line((x, 140, x, 530), fill="black", width=4)
    for pos, text in (
        ((90, 170), "Scheme"),
        ((650, 170), "Median (ms)"),
        ((90, 300), "Alpha"),
        ((650, 300), "12"),
        ((90, 430), "Beta"),
        ((650, 430), "9"),
    ):
        draw.text(pos, text, font=font, fill="black")
    draw.text((90, 560), "Concurrent requests: 32", font=small, fill="black")
    table.save(destination / "scan-table.png")
    chart = Image.new("RGB", (1200, 650), "white")
    draw = ImageDraw.Draw(chart)
    draw.text((80, 30), "Synthetic latency chart", font=font, fill="black")
    draw.line((160, 520, 1100, 520), fill="black", width=4)
    draw.line((160, 520, 160, 140), fill="black", width=4)
    draw.text((500, 570), "Concurrency", font=small, fill="black")
    draw.text((20, 95), "Latency ms", font=small, fill="black")
    draw.line((180, 450, 400, 380, 650, 280, 1050, 180), fill="blue", width=8)
    draw.text((850, 85), "Alpha", font=small, fill="blue")
    chart.save(destination / "chart.png")
    # Deliberately unreadable region: no legible text is asserted by the fixture.
    blur = Image.new("RGB", (1200, 650), (245, 245, 245))
    draw = ImageDraw.Draw(blur)
    for index in range(20):
        draw.line((100, 80 + index * 24, 1100, 80 + index * 24), fill=(238, 238, 238), width=12)
    blur.save(destination / "unreadable.png")
    target = destination / "mixed-10-pages.pdf"
    pdf = canvas.Canvas(str(target), pagesize=(595, 842))
    for page in range(1, 11):
        if page in {7, 8, 9}:
            image = {7: blur, 8: table, 9: chart}[page]
            pdf.drawImage(ImageReader(image), 40, 270, width=515, height=279)
        else:
            pdf.setFont("Helvetica", 13)
            for line, text in enumerate(
                (
                    f"Synthetic research paper - physical page {page}",
                    "This document compares Alpha and Beta under the same controlled workload.",
                    "All figures and numerical results in this fixture are synthetic test data.",
                    "Experimental conditions and limitations must accompany every conclusion.",
                )
            ):
                pdf.drawString(40, 770 - line * 32, text)
        pdf.showPage()
    pdf.save()
    scan = canvas.Canvas(str(destination / "pure-scan.pdf"), pagesize=(595, 842))
    scan.drawImage(ImageReader(table), 40, 270, width=515, height=279)
    scan.showPage()
    scan.save()
    (destination / "sample.txt").write_text(
        "研究动机：比较相同负载下的请求延迟。\n\n实验结果：32 个并发请求，方案甲 12 ms，方案乙 9 ms。",
        encoding="utf-8",
    )
    (destination / "sample.md").write_text(
        "# 实验结果\n\nAlpha: 12 ms; Beta: 9 ms; concurrency: 32.\n", encoding="utf-8"
    )
    (destination / "sample.html").write_text(
        "<html><body><h1>Results</h1><p>Alpha 12 ms, Beta 9 ms.</p><script>DO_NOT_INDEX</script></body></html>",
        encoding="utf-8",
    )
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default=".qa/174/samples")
    args = parser.parse_args()
    print(make_samples(args.output))
