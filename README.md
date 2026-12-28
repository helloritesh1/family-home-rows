# Family Home Rows

A Stremio catalog add-on that rebuilds itself twice a day (shortly after midnight and midday in India, or a few hours later) on GitHub's servers. It only lists titles; it has no videos or streams.

- Popularity and Hindi-dub information: JustWatch India
- Every title was made in Hindi, or a streaming service in India lists it with a Hindi dub. The poster says which: "Made in Hindi" or "Hindi on JioHotstar". A dub is that service's own; other copies of the title may not have it
- Rows have no fixed length: Stremio loads the next 100 titles while scrolling
- Titles with nudity are left out, using IMDb parents-guide votes and age ratings
- Names and posters: Cinemeta

`python3 build.py` rebuilds everything into `docs/`. It needs Python 3, and Pillow for the tag on the posters.

If a source blocks a refresh, it tries again after 10 and 20 minutes. Rows that still fail keep their last version, and the run is marked as failed.
