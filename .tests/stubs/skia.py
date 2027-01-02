"""Top-level skia stubs, the module Talon 1.0 and its betas ship beside `talon`.

Talon uses Skia (Google's 2D graphics library) for all canvas rendering.
These stubs mock the Paint, Rect, Path, and related types. As in Talon, the Rect and
Point2d of `talon.skia`, `talon.types` and `talon.ui` are these same classes.
"""


class _PaintStyle:
    FILL = "fill"
    STROKE = "stroke"
    STROKE_AND_FILL = "stroke_and_fill"


class Font:
    """Mock Skia Font, which Talon's Paint carries as paint.font."""

    def __init__(self):
        self.embolden = False


class Paint:
    """Mock Skia Paint — controls how shapes are drawn.

    In real Talon:
        paint = Paint()
        paint.color = "ff0000ff"  # RRGGBBAA hex
        paint.style = Paint.Style.FILL
        paint.stroke_width = 2
    """

    Style = _PaintStyle

    def __init__(self):
        self.color = "ffffffff"
        self.style = self.Style.FILL
        self.stroke_width = 1
        self.textsize = 16
        self.font = Font()
        self.antialias = True

    def measure_text(self, text):
        """(advance, bounds) like Talon's skia; code reads bounds as [1].

        The width is approximate: real Skia measures with font metrics.
        """
        width = len(text) * self.textsize * 0.6
        return width, Rect(0, -self.textsize, width, self.textsize)

    def snapshot(self):
        """Test helper: return paint state as dict for assertions."""
        return {
            "color": self.color,
            "style": self.style,
            "stroke_width": self.stroke_width,
            "textsize": self.textsize,
        }


class Point2d:
    """2D point used for screen coordinates, mouse positions, etc."""

    def __init__(self, x=0, y=0):
        self.x = x
        self.y = y

    def __repr__(self):
        return f"Point2d(x={self.x}, y={self.y})"

    def __eq__(self, other):
        if not isinstance(other, Point2d):
            return NotImplemented
        return self.x == other.x and self.y == other.y

    def __add__(self, other):
        return Point2d(self.x + other.x, self.y + other.y)

    def __sub__(self, other):
        return Point2d(self.x - other.x, self.y - other.y)


class Rect:
    """Rectangle used for drawing and for window and screen geometry."""

    def __init__(self, x=0, y=0, width=0, height=0):
        self.x = x
        self.y = y
        self.width = width
        self.height = height

    @classmethod
    def from_ltrb(cls, left, top, right, bottom):
        return cls(left, top, right - left, bottom - top)

    @property
    def left(self):
        return self.x

    @property
    def top(self):
        return self.y

    @property
    def right(self):
        return self.x + self.width

    @property
    def bottom(self):
        return self.y + self.height

    @property
    def center(self):
        return Point2d(self.x + self.width / 2, self.y + self.height / 2)

    def contains(self, point) -> bool:
        return (
            self.x <= point.x <= self.x + self.width
            and self.y <= point.y <= self.y + self.height
        )

    def __repr__(self):
        return f"Rect(x={self.x}, y={self.y}, width={self.width}, height={self.height})"

    def __eq__(self, other):
        if not isinstance(other, Rect):
            return NotImplemented
        return (
            self.x == other.x
            and self.y == other.y
            and self.width == other.width
            and self.height == other.height
        )


class Path:
    """Mock Skia Path for complex shapes."""

    def __init__(self):
        self._commands = []

    @classmethod
    def from_svg(cls, svg):
        """Path from SVG path data, the only builder newer Talon keeps."""
        path = cls()
        path._commands.append(("svg", svg))
        return path

    def move_to(self, x, y):
        self._commands.append(("move", x, y))
        return self

    def line_to(self, x, y):
        self._commands.append(("line", x, y))
        return self

    def arc_to(self, rx, ry, x_axis_rotation, large_arc, sweep, x, y):
        self._commands.append(("arc", rx, ry, x, y))
        return self

    def close(self):
        self._commands.append(("close",))
        return self
