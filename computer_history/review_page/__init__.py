"""The labelling page for the model eval: a local web page on 127.0.0.1 over the review queues,
driven by the keyboard or the mouse.

app.py      review_app: the routes (the queue list, a queue's page, one key at a time, the
  |         script), answering only requests addressed to the loopback host and saving the
  |         session after every key; serve runs it on 127.0.0.1
  +-- page.py    the HTML: the queue list with each report, a queue's page, the current
  |              window's fragment (fields, audit marks or finalists' answers, the window as
  |              the models read it, buttons for the mouse) and the report
  +-- keymap.py  every key binding and its help line, in one place
  +-- review.js  the script: keys and clicks to commands, field focus, the search and note
                 prompts, the progress panel while Tab is held

The command opens the queues and calls serve, importing this package only when it runs, since
FastAPI and uvicorn come with the dev extra alone; tests drive review_app with FastAPI's test
client.
"""

from computer_history.review_page.app import REVIEW_HOST, review_app, serve
from computer_history.review_page.keymap import KEYMAP

__all__ = ["KEYMAP", "REVIEW_HOST", "review_app", "serve"]
