- `dk <env> manage` allocates a tty only when stdin and stdout are terminals, so `dk dev manage shell < script.py`
  works from a real terminal (#320).
