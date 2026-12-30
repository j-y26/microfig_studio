"""Labels must fit with the widest common interface font, whatever font this computer prefers."""

from types import SimpleNamespace

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QFormLayout

from microfig_studio.profiles import TEXT_SIZES
from microfig_studio.ui import theme


@pytest.fixture
def wide(qt):
    family = next((f for f in ("DejaVu Sans", "Verdana") if f in QFontDatabase.families()), None)
    if family is None:
        pytest.skip("No wide font is installed.")
    before = qt.font()
    qt.setFont(QFont(family))
    yield family
    qt.setFont(before)
    theme.set_text_size(100)


@pytest.fixture
def opened(wide, window, tmp_path):
    """Two channels of one shot and a separate image."""
    files = [tmp_path / f"{name}.tif" for name in ("20X_a", "20X_b", "other")]
    for file in files:
        tif.imwrite(file, np.zeros((256, 512), "u2"), metadata=None)
    assert window.workspace.open(files)
    assert window.fontInfo().family() == wide
    return window


def settle(qt):
    """A scroll bar changes the width, which changes the layout again."""
    for _ in range(5):
        qt.processEvents()


@pytest.mark.parametrize("percent", TEXT_SIZES)
def test_wide_font_fits(opened, qt, percent):
    window = opened
    window.text_sizes[percent].trigger()
    window.resize(window.minimumSize())
    for tab in window.panels:
        window.open_tab(tab)
        settle(qt)
        assert window.inspector.widget().width() <= window.inspector.viewport().width(), tab.text()
        assert tab.fontMetrics().horizontalAdvance(tab.text()) <= tab.width() - theme.px(3)
    assert window.viewer.width() >= 240
    for form in (window.calibration.setup, window.calibration.more):
        for i in range(form.rowCount()):
            name = form.itemAt(i, QFormLayout.LabelRole).widget()
            assert name.sizeHint().width() <= name.width(), name.text()
    for entry in window.workspace.entries:
        assert entry.row.text(0).split("\n")[1] == "Needs pixel size"
    window.editor.length.setText("5")
    settle(qt)
    # The change mark must not cost any of the text.
    assert all(e.row.text(0).split("\n")[1] == "Needs pixel size •" for e in window.workspace.entries if e.changed)
    assert window.workspace.current.changed


@pytest.mark.parametrize("names,columns", [
    (("Plan Apo 100x", "Plan Apo 63xW"), 1),
    (("40x Oil", "63x Water"), 2),
])
def test_card_buttons_fit(opened, qt, names, columns):
    window, card = opened, opened.card
    window.open_tab(window.calibration_tab)
    qt.processEvents()
    profiles = [SimpleNamespace(name=n, instrument="", collection="", spacing=SimpleNamespace(x=0.5)) for n in names]
    card.offer(profiles, lambda p: p.name)
    settle(qt)
    assert card.columns == columns
    for button, name in zip(card.buttons, names):
        assert button.text() == name and button.width() >= button.sizeHint().width()
    assert window.inspector.widget().width() <= window.inspector.viewport().width()


def test_card_actions_stack_only_when_needed(opened, qt):
    window, card = opened, opened.card
    window.open_tab(window.calibration_tab)
    window.resize(window.minimumSize())
    settle(qt)
    assert card.save.text() == "Save profile…" and card.save.y() == card.browse.y()
    assert all(b.width() >= b.sizeHint().width() for b in (card.browse, card.save))
    card.save.setText("A much longer text than any in use…")
    card.stack_actions()
    settle(qt)
    assert card.save.y() > card.browse.y()


def test_footer_message_is_never_lost(opened, qt):
    window = opened
    window.resize(window.minimumSize())
    qt.processEvents()
    text = "A long message about a finished action. " * 5
    window.notify(text)
    assert window.status.text() != text and window.status.toolTip() == text
    assert window.status.fontMetrics().horizontalAdvance(window.status.text()) <= window.status.width()
