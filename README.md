# Family Home Rows

A Stremio catalog add-on that rebuilds itself every day. It only lists titles; it has no videos or streams.

- Popularity and Hindi-dub information: JustWatch India
- Titles with nudity are left out, using IMDb parents-guide votes and age ratings
- Names and posters: Cinemeta

`python3 build.py` rebuilds everything into `docs/`. It needs nothing beyond Python 3.
