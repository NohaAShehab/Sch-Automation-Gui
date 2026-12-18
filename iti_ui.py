"""Shared colors, controls and scalable line icons for the desktop client."""

from functools import lru_cache
from tkinter import font

import customtkinter as ctk
from PIL import Image, ImageDraw

HEADER = "#651020"
INK = "#30262B"
MUTED = "#70656A"
ACCENT = "#A01830"
HOVER = "#801126"
TINT = "#FCECEF"
GREEN = "#087A59"
RED = "#AD2736"
LINE = "#E6DFE1"
PAPER = "#FFFFFF"
BG = "#F8F6F7"


@lru_cache
def family():
    available = set(font.families())
    return next((name for name in ("Inter", "Segoe UI", "Noto Sans") if name in available), "Arial")


def face(size=14, bold=False):
    return ctk.CTkFont(family=family(), size=size, weight="bold" if bold else "normal")


@lru_cache
def icon(name, color=ACCENT, size=18):
    """Draw at high resolution so icons stay crisp without external asset paths."""
    image = Image.new("RGBA", (96, 96))
    draw = ImageDraw.Draw(image)

    def line(*points):
        draw.line([v * 4 for v in points], fill=color, width=8, joint="curve")

    def box(x, y, w, h, radius=2):
        draw.rounded_rectangle((x*4, y*4, w*4, h*4), radius=radius*4, outline=color, width=8)

    if name == "calendar":
        box(2, 4, 22, 22, 3)
        line(7, 2, 7, 7)
        line(17, 2, 17, 7)
        line(3, 10, 21, 10)
        line(8, 15, 11, 18, 16, 13)
    elif name == "activity":
        line(1, 12, 6, 12, 10, 3, 14, 21, 18, 12, 23, 12)
    elif name == "chart":
        line(4, 20, 4, 12)
        line(12, 20, 12, 3)
        line(20, 20, 20, 8)
    elif name == "folder":
        line(2, 18, 2, 6, 4, 4, 10, 4, 13, 7, 20, 7, 22, 9, 22, 18, 20, 20, 4, 20, 2, 18)
    elif name == "person":
        box(7, 2, 17, 12, 5)
        line(3, 22, 3, 20, 5, 16, 9, 15, 15, 15, 19, 16, 21, 20, 21, 22)
    elif name == "lock":
        box(5, 10, 19, 22)
        box(8, 2, 16, 12, 4)
    elif name == "settings":
        for y, x in ((6, 8), (17, 16)):
            line(2, y, x-3, y)
            line(x+3, y, 22, y)
            box(x-3, y-3, x+3, y+3, 3)
    elif name == "sheet":
        box(4, 2, 20, 22)
        line(5, 8, 19, 8)
        line(5, 15, 19, 15)
        line(11, 8, 11, 21)
    elif name == "tracks":
        line(1, 8, 12, 2, 23, 8, 12, 14, 1, 8)
        line(2, 12, 12, 18, 22, 12)
        line(2, 16, 12, 22, 22, 16)
    elif name == "check":
        box(1, 1, 23, 23, 11)
        line(7, 12, 11, 16, 17, 9)
    elif name == "clock":
        box(1, 1, 23, 23, 11)
        line(12, 6, 12, 12, 16, 15)
    elif name == "play":
        draw.polygon((22, 9, 85, 48, 22, 87), fill=color)
    elif name == "stop":
        draw.rounded_rectangle((14, 14, 82, 82), radius=8, fill=color)
    else:
        raise ValueError(name)
    return ctk.CTkImage(image, size=(size, size))


def frame(parent, color="transparent", **kwargs):
    return ctk.CTkFrame(parent, fg_color=color, corner_radius=0, **kwargs)


def card(parent):
    return ctk.CTkFrame(parent, fg_color=PAPER, border_width=1, border_color=LINE, corner_radius=14)


def label(parent, text, size=14, color=INK, bold=False, height=0, **kwargs):
    anchor = "center" if "fg_color" in kwargs else "w"
    return ctk.CTkLabel(parent, text=text, font=face(size, bold), text_color=color,
                        height=height, anchor=anchor, justify="left", **kwargs)


def button(parent, text, command, **kwargs):
    style = dict(height=36, width=108, corner_radius=8, font=face(13, True),
                 border_color=LINE, border_width=1, fg_color=PAPER, hover_color=TINT,
                 text_color=INK, text_color_disabled="#998C91")
    return ctk.CTkButton(parent, text=text, command=command, **(style | kwargs))


def entry(parent, **kwargs):
    return ctk.CTkEntry(parent, height=40, corner_radius=8, border_width=1,
                        fg_color=PAPER, border_color="#D7CCCF", text_color=INK,
                        placeholder_text_color=MUTED, font=face(), **kwargs)
