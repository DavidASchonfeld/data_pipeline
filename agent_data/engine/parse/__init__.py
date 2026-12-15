# The parse layer: turns one raw document (bytes) into an ordered list of elements — headings, paragraphs and
# tables (tables as Markdown). base.py is the interface; html_bs4.py and docling.py are the adapters.
# To add a parser: write one module implementing Parser and register it in agent_data/platform.py.
