"""Render the shared, font-independent EXIAOR desktop and extension artwork."""
from pathlib import Path

from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def render():
    source = Path(__file__).with_name('exiaor.svg')
    target = source.resolve().parents[1] / 'src/exiaor_eda_mcp/data/exiaor.png'
    renderer = QSvgRenderer(str(source))
    if not renderer.isValid():
        raise ValueError('Invalid EXIAOR artwork')
    image = QImage(512, 512, QImage.Format.Format_ARGB32)
    image.fill(0)
    with QPainter(image) as painter:
        renderer.render(painter)
    if not image.save(str(target)):
        raise OSError('Could not save EXIAOR artwork')


if __name__ == '__main__':
    render()
