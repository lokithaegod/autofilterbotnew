"""Read dated release rows only, skipping rankings, cast and reference tables."""
from calendar import month_name
from datetime import date
from html.parser import HTMLParser
import re


class Releases(HTMLParser):
    def __init__(self, year):
        super().__init__()
        self.year = year
        self.rows = []
        self.cell = None
        self.active = False
        self.month = self.day = None
        self.cells = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.active = False
            self.month = self.day = None
        elif tag == "tr":
            self.cells = []
        elif tag in ("td", "th"):
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("th","td") and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()))
            self.cell = None
        if tag == "table":
            self.active = False
        if tag != "tr" or not self.cells:
            return
        cells = list(self.cells)
        if cells[0].lower() == "opening":
            self.active = len(cells)>1 and cells[1].lower()=="title"
            return
        if not self.active:
            return
        months = [m.lower() for m in month_name]
        first = cells[0].replace(" ","").lower()
        if first and first in months:
            self.month = months.index(first)
            self.day = None
            cells.pop(0)
        if cells and re.fullmatch(r"[0-9]{1,2}",cells[0]):
            self.day = int(cells.pop(0))
        if not self.month or not self.day or len(cells)<3:
            return
        try:
            released = date(self.year,self.month,self.day)
        except ValueError:
            return
        name = re.sub(r"\[.*?\]","",cells[0]).strip(" *†")
        if name:
            self.rows.append((released,name))


def malayalam(year):
    import requests
    url = f"https://en.wikipedia.org/wiki/List_of_Malayalam_films_of_{year}"
    response = requests.get(url, headers={"User-Agent":
        "CineBuddyMovieList/1.1 (https://github.com/lokithaegod/autofilterbotnew)"},
        timeout=25,allow_redirects=False)
    response.raise_for_status()
    parser = Releases(year)
    parser.feed(response.content.decode("utf-8"))
    return parser.rows
