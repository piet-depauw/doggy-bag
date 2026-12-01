# Contributing

Issues and pull requests are welcome.

## Reporting a problem

Please include:

- the command you ran and its full output (remove personal paths if you like);
- your OS, Python version (`python3 --version`) and exiftool version (`exiftool -ver`);
- for matching problems: the **names** of the photo and its `.json` file, and the
  JSON content with personal data removed. Never attach your actual photos.

## Development

- Python 3.9+, standard library only. exiftool is the only external program.
- Run the tests: `python3 -m unittest discover -s tests -t . -v`.
- New Takeout quirk? Add it to the synthetic takeout in `tests/test_end_to_end.py`
  first, watch the test fail, then fix it.
- Anything that moves or changes files must have a dry run and write a manifest.
  Never delete; move to quarantine.
