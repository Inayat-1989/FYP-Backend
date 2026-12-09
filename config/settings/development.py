from .base import *

DEBUG = True
ALLOWED_HOSTS = ["*"]
MIN_ELECTION_LEAD_HOURS = env.int("MIN_ELECTION_LEAD_HOURS", default=0)
