"""The empty board illustration is never part of mirrored geometry."""
import pytest

from exiaor_eda_mcp.desktop_board_canvas import BACKGROUND, BOARD, BoardCanvas


@pytest.mark.parametrize('size', [(260, 235), (602, 556)])
def test_empty_canvas_has_no_exportable_scene(qapp, size):
    canvas = BoardCanvas()
    try:
        canvas.resize(*size)
        canvas.show()
        qapp.processEvents()
        image = canvas.viewport().grab().toImage()
        assert image.pixelColor(4, 4) != image.pixelColor(image.width() - 5, image.height() - 5)
        assert not canvas.scene().items()
        with pytest.raises(ValueError, match='PCB'):
            canvas.thumbnail(200)
    finally:
        canvas.close()


def test_mirror_and_thumbnail_keep_board_fill(qapp):
    canvas = BoardCanvas()
    outline = dict(kind='outline', ref='', net='', layers=['outline'], geometry=[{
        'contours': [dict(start=[0, 0], segments=[[30, 0], [30, 20], [0, 20]], closed=True)]
    }])
    try:
        canvas.resize(400, 300)
        canvas.show()
        canvas.set_mirror({'layers': []}, [outline], {'outline'})
        qapp.processEvents()
        assert canvas.loaded
        for image in (canvas.viewport().grab().toImage(), canvas.thumbnail(200)):
            assert image.pixelColor(4, 4).name() == BACKGROUND
            assert image.pixelColor(image.width() // 2, image.height() // 2).name() == BOARD
    finally:
        canvas.close()
