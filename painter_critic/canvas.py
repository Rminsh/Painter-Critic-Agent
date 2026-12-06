"""The 200x200 digital canvas and the drawing tools exposed to the Painter."""

from __future__ import annotations

import io
import random
from pathlib import Path
from typing import Callable

from PIL import Image, ImageChops, ImageColor, ImageDraw

SIZE = 200
SMOOTH = 4  # shapes are drawn 4x larger and averaged down, for smooth edges
VIEW_SCALE = 4  # the agents look at an enlarged view; the saved file is 200x200
GRID_STEP = 20
MARGIN = 28  # room for the coordinate labels around the grid view


def _rgba(color: str) -> tuple[int, int, int, int]:
    # The model sometimes wraps the colour in an extra pair of quotes.
    return ImageColor.getcolor(color.strip(" '\""), "RGBA")


def _points(points: list[list[int]], minimum: int) -> list[tuple[int, int]]:
    if len(points) < minimum or any(len(p) != 2 for p in points):
        raise ValueError(f"expected a list of at least {minimum} [x, y] pairs")
    return [(round(x), round(y)) for x, y in points]


def _box(x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
    """Order the corners, so that the model may give them either way round."""
    x0, x1 = sorted((round(x0), round(x1)))
    y0, y1 = sorted((round(y0), round(y1)))
    return x0, y0, x1, y1


def _big_box(x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
    """The same inclusive pixel box on the 4x drawing surface."""
    return x0 * SMOOTH, y0 * SMOOTH, (x1 + 1) * SMOOTH - 1, (y1 + 1) * SMOOTH - 1


def _big_points(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return [(x * SMOOTH + SMOOTH // 2, y * SMOOTH + SMOOTH // 2) for x, y in points]


class Canvas:
    """A pixel canvas made of named, transparent layers.

    The public methods listed in `tools` are the Painter's tools. ADK builds
    each tool's schema from the signature and docstring, so those docstrings
    are part of the Painter's prompt.
    """

    def __init__(self) -> None:
        # Dicts keep insertion order: the first layer is at the back.
        self._layers: dict[str, Image.Image] = {}
        self._strokes: dict[str, list[str]] = {}
        # Layers and strokes as they were at the end of each round.
        self._rounds: dict[int, tuple[dict, dict]] = {}

    # ------------------------------------------------------------- tools
    def draw_gradient(
        self, layer: str, x0: int, y0: int, x1: int, y1: int,
        top_color: str, bottom_color: str,
    ) -> dict:
        """Fills a rectangle with a smooth vertical colour gradient.

        Best for large areas such as sky, water or ground.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            x0: Left edge, 0-199.
            y0: Top edge, 0-199.
            x1: Right edge (inclusive), 0-199.
            y1: Bottom edge (inclusive), 0-199.
            top_color: Hex colour at the top, #RRGGBB or #RRGGBBAA.
            bottom_color: Hex colour at the bottom, #RRGGBB or #RRGGBBAA.
        """
        x0, y0, x1, y1 = _box(x0, y0, x1, y1)
        top, bottom = _rgba(top_color), _rgba(bottom_color)
        paint = self._blank()
        draw = ImageDraw.Draw(paint)
        for y in range(y0, y1 + 1):
            t = (y - y0) / max(1, y1 - y0)
            color = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))
            draw.line([(x0, y), (x1, y)], fill=color)
        return self._blend(
            layer, paint, f"gradient ({x0},{y0})-({x1},{y1}) {top_color} to {bottom_color}"
        )

    def draw_rectangle(
        self, layer: str, x0: int, y0: int, x1: int, y1: int, color: str
    ) -> dict:
        """Draws a filled, axis-aligned rectangle.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            x0: Left edge, 0-199.
            y0: Top edge, 0-199.
            x1: Right edge (inclusive), 0-199.
            y1: Bottom edge (inclusive), 0-199.
            color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
        """
        box = _box(x0, y0, x1, y1)
        fill = _rgba(color)
        return self._shape(
            layer,
            lambda d: d.rectangle(_big_box(*box), fill=fill),
            f"rectangle ({box[0]},{box[1]})-({box[2]},{box[3]}) {color}",
        )

    def draw_ellipse(
        self, layer: str, cx: int, cy: int, rx: int, ry: int, color: str
    ) -> dict:
        """Draws a filled ellipse, or a circle when rx equals ry.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            cx: Centre x.
            cy: Centre y.
            rx: Horizontal radius in pixels.
            ry: Vertical radius in pixels.
            color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
        """
        rx, ry = abs(rx), abs(ry)
        box = _box(cx - rx, cy - ry, cx + rx, cy + ry)
        fill = _rgba(color)
        return self._shape(
            layer,
            lambda d: d.ellipse(_big_box(*box), fill=fill),
            f"ellipse centre ({cx},{cy}) radii {rx},{ry} {color}",
        )

    def draw_polygon(self, layer: str, points: list[list[int]], color: str) -> dict:
        """Draws a filled polygon. Use it for any irregular, tapered or slanted shape.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            points: At least three [x, y] corners in order along the outline.
            color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
        """
        pts, fill = _points(points, 3), _rgba(color)
        return self._shape(
            layer,
            lambda d: d.polygon(_big_points(pts), fill=fill),
            f"polygon {pts} {color}",
        )

    def draw_shaded_polygon(
        self, layer: str, points: list[list[int]],
        from_point: list[int], from_color: str,
        to_point: list[int], to_color: str,
    ) -> dict:
        """Draws a polygon whose colour changes smoothly in any direction.

        Use it to make a surface look round or lit from one side, or to let a
        shape fade away by giving one of the colours an opacity of 00.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            points: At least three [x, y] corners in order along the outline.
            from_point: The [x, y] position where the colour is from_color.
            from_color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
            to_point: The [x, y] position where the colour has become to_color.
            to_color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
        """
        pts = _points(points, 3)
        (ax, ay), (bx, by) = _points([from_point, to_point], 2)
        dx, dy = bx - ax, by - ay
        if dx == dy == 0:
            raise ValueError("from_point and to_point must be different")
        start, end = _rgba(from_color), _rgba(to_color)
        ramp = []  # colour for each 1/255 of the way
        for i in range(256):
            ramp.append(tuple(round(a + (b - a) * i / 255) for a, b in zip(start, end)))
        paint = self._blank()
        paint.putdata([
            ramp[round(255 * min(1, max(0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy))))]
            for y in range(SIZE) for x in range(SIZE)
        ])
        outline = Image.new("L", (SIZE * SMOOTH,) * 2, 0)
        ImageDraw.Draw(outline).polygon(_big_points(pts), fill=255)
        mask = outline.resize((SIZE, SIZE), Image.Resampling.BOX)
        paint.putalpha(ImageChops.multiply(paint.getchannel("A"), mask))
        return self._blend(
            layer, paint,
            f"shaded polygon {pts} from {(ax, ay)} {from_color} to {(bx, by)} {to_color}",
        )

    def draw_line(
        self, layer: str, points: list[list[int]], color: str, width: int
    ) -> dict:
        """Draws a brush stroke: connected line segments through the points.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            points: At least two [x, y] points; more points give a curved stroke.
            color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
            width: Stroke width in pixels, 1-20.
        """
        pts, fill = _points(points, 2), _rgba(color)
        width = max(1, min(20, round(width)))
        return self._shape(
            layer,
            lambda d: d.line(
                _big_points(pts), fill=fill, width=width * SMOOTH, joint="curve"
            ),
            f"line {pts} {color} width {width}",
        )

    def draw_glow(self, layer: str, cx: int, cy: int, radius: int, color: str) -> dict:
        """Paints a soft round glow: strongest at the centre, fading to nothing.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            cx: Centre x.
            cy: Centre y.
            radius: Distance in pixels at which the glow has faded out, 2-150.
            color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity at the centre).
        """
        radius = max(2, min(150, round(radius)))
        r, g, b, a = _rgba(color)
        # Pillow's gradient is 0 at the centre and 255 only in the corners, so
        # it is rescaled to have faded out completely at `radius`.
        fade = Image.radial_gradient("L").resize((2 * radius + 1,) * 2)
        alpha = fade.point(lambda v: round(a * max(0.0, 1 - v * 2**0.5 / 255) ** 2))
        mask = Image.new("L", (SIZE, SIZE), 0)
        mask.paste(alpha, (round(cx) - radius, round(cy) - radius))
        paint = Image.new("RGBA", (SIZE, SIZE), (r, g, b, 0))
        paint.putalpha(mask)
        return self._blend(layer, paint, f"glow centre ({cx},{cy}) radius {radius} {color}")

    def draw_pixels(self, layer: str, pixels: list[list[int]], color: str) -> dict:
        """Sets many individual pixels to one colour, for the finest details.

        Args:
            layer: Name of the layer to paint on; created on top if new.
            pixels: List of [x, y] pixels. Give many pixels per call.
            color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
        """
        pts, paint = _points(pixels, 1), self._blank()
        ImageDraw.Draw(paint).point(pts, fill=_rgba(color))
        return self._blend(layer, paint, f"{len(pts)} pixels {pts} {color}")

    def draw_speckles(
        self, layer: str, x0: int, y0: int, x1: int, y1: int, color: str, count: int
    ) -> dict:
        """Scatters single pixels over what is already painted on a layer, as texture.

        Speckles stick only to the painted parts of that layer, so they never
        spill over the edge of a shape.

        Args:
            layer: Name of an existing layer that already has paint on it.
            x0: Left edge of the area, 0-199.
            y0: Top edge of the area, 0-199.
            x1: Right edge (inclusive), 0-199.
            y1: Bottom edge (inclusive), 0-199.
            color: Hex colour, #RRGGBB or #RRGGBBAA (AA = opacity).
            count: Number of pixels to scatter, 1-2000.
        """
        self._require(layer)
        x0, y0, x1, y1 = _box(x0, y0, x1, y1)
        count = max(1, min(2000, round(count)))
        rng = random.Random(f"{x0},{y0},{x1},{y1},{color},{count}")  # reproducible
        painted = self._layers[layer].getchannel("A")
        pts = [(rng.randint(x0, x1), rng.randint(y0, y1)) for _ in range(count)]
        pts = [
            p for p in pts
            if 0 <= p[0] < SIZE and 0 <= p[1] < SIZE and painted.getpixel(p) > 127
        ]
        paint = self._blank()
        ImageDraw.Draw(paint).point(pts, fill=_rgba(color))
        return self._blend(
            layer, paint, f"speckles ({x0},{y0})-({x1},{y1}) {color} count {count}"
        )

    def clear_layer(self, layer: str) -> dict:
        """Erases everything on one layer so that it can be redrawn cleanly.

        The layer keeps its place in the stack; other layers are untouched.

        Args:
            layer: Name of an existing layer.
        """
        self._require(layer)
        self._layers[layer] = self._blank()
        self._strokes[layer] = []
        return {"status": "ok"}

    def move_layer(self, layer: str, behind: str) -> dict:
        """Moves a layer so that it lies directly behind another layer.

        Args:
            layer: Name of the existing layer to move.
            behind: Name of the existing layer that should cover it.
        """
        self._require(layer)
        self._require(behind)
        if layer == behind:
            raise ValueError("a layer cannot be moved behind itself")
        order = [name for name in self._layers if name != layer]
        order.insert(order.index(behind), layer)
        self._layers = {name: self._layers[name] for name in order}
        return {"status": "ok", "order_back_to_front": order}

    def inspect_point(self, x: int, y: int) -> dict:
        """Tells which layers have paint at a position, from front to back.

        Use it to find out which layer causes a mistake you see, before fixing it.

        Args:
            x: Horizontal position, 0-199.
            y: Vertical position, 0-199.
        """
        x, y = round(x), round(y)
        if not (0 <= x < SIZE and 0 <= y < SIZE):
            raise ValueError("the position is off the canvas")
        found = []
        for name in reversed(self._layers):
            r, g, b, a = self._layers[name].getpixel((x, y))
            if a:
                found.append(f"{name}: #{r:02X}{g:02X}{b:02X}, opacity {round(a / 2.55)}%")
        return {"front_to_back": found}

    def restore_round(self, round_number: int) -> dict:
        """Brings the whole picture back to how it was at the end of a round.

        Everything painted since then is lost. Use it when the picture has
        become worse and an earlier version is a better starting point.

        Args:
            round_number: Number of an earlier, finished round.
        """
        if round_number not in self._rounds:
            raise ValueError(f"no such round; finished rounds: {list(self._rounds)}")
        layers, strokes = self._rounds[round_number]
        self._layers = dict(layers)
        self._strokes = {name: list(notes) for name, notes in strokes.items()}
        return {"status": "ok", "message": f"The picture is as it was after round {round_number}."}

    @property
    def tools(self) -> list[Callable[..., dict]]:
        return [
            self.draw_gradient,
            self.draw_rectangle,
            self.draw_ellipse,
            self.draw_polygon,
            self.draw_shaded_polygon,
            self.draw_line,
            self.draw_glow,
            self.draw_pixels,
            self.draw_speckles,
            self.clear_layer,
            self.move_layer,
            self.inspect_point,
            self.restore_round,
        ]

    # --------------------------------------------------------- internals
    @staticmethod
    def _blank(scale: int = 1) -> Image.Image:
        return Image.new("RGBA", (SIZE * scale,) * 2, (0, 0, 0, 0))

    def _require(self, layer: str) -> None:
        if layer not in self._layers:
            raise ValueError(f"no layer named {layer!r}; layers: {list(self._layers)}")

    def _shape(
        self, layer: str, paint: Callable[[ImageDraw.ImageDraw], None], note: str
    ) -> dict:
        big = self._blank(SMOOTH)
        paint(ImageDraw.Draw(big))
        small = big.resize((SIZE, SIZE), Image.Resampling.BOX)
        return self._blend(layer, small, note)

    def _blend(self, layer: str, paint: Image.Image, note: str) -> dict:
        if paint.getchannel("A").getbbox() is None:
            return {"status": "warning", "message": "Nothing was painted: off the canvas, transparent, or no paint there."}
        covered = []
        if layer not in self._layers:
            area = paint.getchannel("A").point(lambda v: 255 if v else 0)
            covered = [
                name for name, image in self._layers.items()
                if ImageChops.multiply(image.getchannel("A"), area).getbbox()
            ]
        self._layers[layer] = Image.alpha_composite(
            self._layers.get(layer, self._blank()), paint
        )
        self._strokes.setdefault(layer, []).append(note)
        if covered:
            return {
                "status": "ok",
                "message": f"New layer {layer!r} is on top and covers parts of: "
                f"{', '.join(covered)}. If any of these should be in front of it, use move_layer.",
            }
        return {"status": "ok"}

    # ------------------------------------------------------------- views
    @property
    def image(self) -> Image.Image:
        """All layers flattened onto white: the actual drawing."""
        result = Image.new("RGBA", (SIZE, SIZE), "white")
        for layer in self._layers.values():
            result = Image.alpha_composite(result, layer)
        return result.convert("RGB")

    def describe_layers(self) -> str:
        """The layer stack and how each layer was painted, back to front."""
        if not self._layers:
            return "No layers yet; the canvas is blank white."
        lines = []
        for name in self._layers:
            lines.append(f"[{name}]" + ("" if self._strokes[name] else " (empty)"))
            lines += [
                f"  - {note if len(note) <= 300 else note[:300] + '...'}"
                for note in self._strokes[name]
            ]
        return "\n".join(lines)

    def finish_round(self, number: int, path: Path) -> None:
        """Save the drawing as a PNG and remember its layers for restore_round."""
        self.image.save(path)
        strokes = {name: list(notes) for name, notes in self._strokes.items()}
        self._rounds[number] = (dict(self._layers), strokes)


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def enlarged(image: Image.Image) -> Image.Image:
    """The canvas exactly as it is, only with bigger pixels."""
    return image.resize((SIZE * VIEW_SCALE,) * 2, Image.Resampling.NEAREST)


def quarters(image: Image.Image) -> list[tuple[str, Image.Image]]:
    """The four quarters of the canvas, magnified, for inspecting details."""
    half = SIZE // 2
    views = []
    for y, row in ((0, "top"), (half, "bottom")):
        for x, column in ((0, "left"), (half, "right")):
            crop = image.crop((x, y, x + half, y + half))
            label = f"{row} {column} quarter (x {x}-{x + half - 1}, y {y}-{y + half - 1})"
            views.append((label, crop.resize((half * 8,) * 2, Image.Resampling.NEAREST)))
    return views


def with_grid(image: Image.Image) -> Image.Image:
    """The enlarged canvas under a labelled grid, for reading off coordinates."""
    side = SIZE * VIEW_SCALE
    view = Image.new("RGB", (side + 2 * MARGIN,) * 2, "white")
    view.paste(enlarged(image), (MARGIN, MARGIN))
    lines = Image.new("RGBA", view.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(lines)
    for value in range(0, SIZE + 1, GRID_STEP):
        p = MARGIN + value * VIEW_SCALE
        for offset, color in ((0, (0, 0, 0, 110)), (1, (255, 255, 255, 110))):
            draw.line([(p + offset, MARGIN), (p + offset, MARGIN + side)], fill=color)
            draw.line([(MARGIN, p + offset), (MARGIN + side, p + offset)], fill=color)
        for edge in (MARGIN // 2, MARGIN + side + MARGIN // 2):
            draw.text((p, edge), str(value), fill="black", anchor="mm", font_size=14)
            draw.text((edge, p), str(value), fill="black", anchor="mm", font_size=14)
    return Image.alpha_composite(view.convert("RGBA"), lines).convert("RGB")
