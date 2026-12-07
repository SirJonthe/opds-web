"""Production application launcher using Waitress."""

import argparse
from waitress import serve
from wsgi import application


argparser = argparse.ArgumentParser()
argparser.add_argument(
    "--host",
    default="0.0.0.0",
    help="Address to bind to"
)
argparser.add_argument(
    "--port",
    type=int,
    default=8080,
    help="Port to listen on"
)
args = argparser.parse_args()

serve(application, host=args.host, port=args.port)
