"""Ultimate Topic List: "I want to learn ___" -> a map of topics with prerequisites, then checked resources.

schema.py    clean a model's skeleton into the stored form (valid ids, no cycles)
store.py     one JSON file per curriculum, atomic writes
generate.py  stage 1: the skeleton, one model call
links.py     is a URL alive? (HEAD, then GET)
enrich.py    stage 2: search, check the links, let the model choose among them
tasks.py     the three tasks of a topic in the chat: the teacher's instructions, and its verdict
service.py   the HTTP API and the background queue
"""
