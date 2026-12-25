"""Gooclaim: PDFs are read by gooclaim-common-data-extraction, not here (T561).

That service looks at every page first and sends it to the parser that suits it, so a
table stays a table. It is asked over HTTP: a file is sent, and its Markdown is asked for
until it is there. Off while ``DOCUMENT_READING_URL`` is empty; PDFs are then read here, as
upstream does.
"""
