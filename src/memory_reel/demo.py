"""Generate demo pictures with no external media or model."""

from datetime import date, timedelta
import random

from PIL import Image, ImageDraw, ImageOps


PALETTES = (
    ("#eaa687", "#51486e", "#cbc2a7", "#203e50"),
    ("#bfccad", "#258389", "#ecbb89", "#16384b"),
    ("#b79ac6", "#574576", "#e8bda0", "#352f61"),
    ("#e4caba", "#597378", "#c7a270", "#315661"),
    ("#bfd3cf", "#36797a", "#ceab8c", "#214759"),
)


def postcard(index):
    colors = PALETTES[index % len(PALETTES)]
    rng = random.Random(index + 17)
    width, height = 900, 630
    image = Image.new("RGB", (width, height), colors[0])
    draw = ImageDraw.Draw(image)
    sun_x, sun_y = rng.randrange(110, 790), rng.randrange(95, 230)
    draw.ellipse((sun_x - 44, sun_y - 44, sun_x + 44, sun_y + 44), fill="#fae3a9")
    line = rng.randrange(270, 347)
    draw.rectangle((0, line, width, height), fill=colors[1])
    islands = [(0, line + 6), *((x, line - rng.randrange(8, 100)) for x in range(0, width + 1, 90)), (width, line + 6)]
    draw.polygon(islands, fill=colors[3])
    shore = [(0, height * .86), (width * .3, height * .75), (width * .65, height * .86),
             (width, height * .77), (width, height), (0, height)]
    draw.polygon(shore, fill=colors[2])
    for y in range(line + 18, round(height * .74), 18):
        x = rng.randrange(0, width - 120)
        draw.line((x, y, x + rng.randrange(20, 120), y), fill="#ede1bd", width=2)
    boat = rng.randrange(100, width - 120)
    y = line + 110
    draw.polygon(((boat - 29, y), (boat + 47, y), (boat + 33, y + 12), (boat - 14, y + 12)), fill="#332a3b")
    draw.polygon(((boat + 4, y - 83), (boat + 4, y - 8), (boat - 34, y - 8)), fill="#fbecd6")
    return image


def make_demo(directory):
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / "photos"
    source.mkdir()
    dates = [date(2024, 8, 9) + timedelta(days=(i - 2) // 2) for i in range(10)]
    for i, photographed in enumerate(dates):
        trip_folder = source / ("phone" if i % 2 else "camera")
        trip_folder.mkdir(exist_ok=True)
        image = postcard(i)
        metadata = image.getexif()
        metadata[36867] = photographed.strftime("%Y:%m:%d 14:30:00")
        image.save(trip_folder / f"{photographed:%Y%m%d}_{i:02}.jpg", quality=93, exif=metadata)
    reference = directory / "reference.jpg"
    ImageOps.contain(postcard(4), (225, 225)).save(reference, quality=72)
    return source, reference
