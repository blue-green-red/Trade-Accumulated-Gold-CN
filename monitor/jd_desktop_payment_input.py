"""Payment-key compatibility wrapper over shared foreground control input."""
from .jd_desktop_input import click_element


def click_payment_key(reader, window, key):
    return click_element(reader, window, key)
