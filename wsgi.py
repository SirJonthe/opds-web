"""WSGI entry point for production servers."""

from main import server


application = server.client
