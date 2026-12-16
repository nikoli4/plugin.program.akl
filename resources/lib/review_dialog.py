"""Reusable modal review dialog for AKL operations."""

import logging

import xbmcgui

from . import globals

logger = logging.getLogger(__name__)

CONTINUE_CONTROL = 101
CANCEL_CONTROL = 102
TITLE_CONTROL = 103
TEXT_CONTROL = 104
SCROLL_CONTROL = 105

CANCEL_ACTIONS = frozenset((9, 10, 92))


class ReviewDialog(xbmcgui.WindowXMLDialog):

    def __init__(self, *args, **kwargs):
        self.review_title = ""
        self.review_text = ""
        self.continue_label = "Continue"
        self.cancel_label = "Cancel"
        self.informational = False
        self.initialization_failed = False
        self.confirmed = False

    def onInit(self):
        try:
            self.getControl(TITLE_CONTROL).setLabel(self.review_title)
            self.getControl(TEXT_CONTROL).setText(self.review_text)
            if self.informational:
                self.getControl(CANCEL_CONTROL).setLabel(
                    self.cancel_label
                )
            else:
                self.getControl(CONTINUE_CONTROL).setLabel(
                    self.continue_label
                )
                self.getControl(CANCEL_CONTROL).setLabel(
                    self.cancel_label
                )

            self.setFocusId(CANCEL_CONTROL)
        except Exception:
            logger.exception("AKL_REVIEW: Dialog initialization failed.")
            self.initialization_failed = True
            self.confirmed = False
            self.close()

    def onClick(self, control_id):
        if self.informational:
            if control_id == CANCEL_CONTROL:
                self.confirmed = False
                self.close()
            return

        if control_id == CONTINUE_CONTROL:
            self.confirmed = True
            self.close()
        elif control_id == CANCEL_CONTROL:
            self.confirmed = False
            self.close()

    def onAction(self, action):
        if action.getId() in CANCEL_ACTIONS:
            self.confirmed = False
            self.close()


def _confirm_custom_review(
    title,
    text,
    continue_label="Continue",
    cancel_label="Cancel",
):
    """Return True only after explicit user confirmation."""
    dialog = None

    try:
        dialog = ReviewDialog(
            "script-akl-review.xml",
            globals.addon_path,
            "default",
            "1080i",
        )

        dialog.review_title = str(title)
        dialog.review_text = str(text)
        dialog.continue_label = str(continue_label)
        dialog.cancel_label = str(cancel_label)
        dialog.confirmed = False

        dialog.doModal()
        return dialog.confirmed is True

    except Exception:
        logger.exception("AKL_REVIEW: Unable to display review.")
        return False

    finally:
        if dialog is not None:
            del dialog



def confirm_review(
    title,
    text,
    continue_label="Continue",
    cancel_label="Cancel",
):
    """Choose the appropriate review dialog for each operation."""

    import logging
    import xbmc
    import xbmcgui

    logger = logging.getLogger(__name__)

    try:
        if xbmc.Monitor().abortRequested():
            return False

        title = str(title)
        text = str(text)
        continue_label = str(continue_label)
        cancel_label = str(cancel_label)

        informational = (
            continue_label.casefold() == "done"
            and cancel_label.casefold() == "close"
        )

        if informational:
            xbmcgui.Dialog().textviewer(title, text)
            return False

        # Longer actionable reviews retain their integrated
        # confirmation buttons and scrollable content.
        return _confirm_custom_review(
            title,
            text,
            continue_label=continue_label,
            cancel_label=cancel_label,
        ) is True

    except Exception:
        logger.exception(
            "AKL_REVIEW: Unable to display review."
        )
        return False

def show_information_review(title, text, button_label="Close"):
    """Display a scrollable report with one dismissal button."""
    import xbmc

    dialog = None

    try:
        if xbmc.Monitor().abortRequested():
            return

        dialog = ReviewDialog(
            "script-akl-information.xml",
            globals.addon_path,
            "default",
            "1080i",
        )

        dialog.review_title = str(title)
        dialog.review_text = str(text)
        dialog.informational = True
        dialog.cancel_label = str(button_label)
        dialog.confirmed = False

        dialog.doModal()

        if dialog.initialization_failed:
            raise RuntimeError(
                "Informational review initialization failed."
            )

    except Exception:
        logger.exception(
            "AKL_REVIEW: Unable to display information review."
        )
        raise

    finally:
        if dialog is not None:
            del dialog

