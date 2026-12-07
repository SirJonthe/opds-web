"""OPDS web client entry point."""

from flask import Response, request, redirect, send_file, after_this_request
import os
import tempfile
import subprocess
import requests
import app
import argparse
import ui
from urllib.parse import urlencode
import json
import opds


server = app.App()


class ConversionInputTooLarge(Exception):
    """Raised when a conversion source exceeds the configured size limit."""


def _cleanup_file(path : str | None):
    if path is not None:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def _download_conversion_input(url : str, auth : tuple[str, str], output_file):
    """Streams a conversion source to disk with a size limit."""
    with requests.get(url, auth=auth, stream=True, timeout=app.HTTP_TIMEOUT) as response:
        response.raise_for_status()
        content_length = response.headers.get("Content-Length")
        if content_length is not None:
            try:
                if int(content_length) > app.MAX_CONVERSION_INPUT_BYTES:
                    raise ConversionInputTooLarge()
            except ValueError:
                pass
        total = 0
        for chunk in response.iter_content(chunk_size=8192):
            total += len(chunk)
            if total > app.MAX_CONVERSION_INPUT_BYTES:
                raise ConversionInputTooLarge()
            output_file.write(chunk)


def _download_extension(extension : str) -> str:
    """Returns the filename extension a downloaded file should use."""
    extension = extension.lower().lstrip(".")
    if extension == "kepub":
        return "kepub.epub"
    return extension


@server.client.route("/")
def index():
    """The index page/server browser page.
    
    Returns:
        A string containing HTML.
    """
    return ui.UI.servers(server.get_servers(), "browse", "add_server", "remove_server")


@server.client.route("/browse")
def browse():
    """The directory browser page.
    
    Returns:
        A string containing HTML.
    """
    url : str = request.args["url"]
    reader = server.get_feed_reader(url, ui.UI.login(url, request.url, "store_auth"), int(request.args.get("page", "1")))
    if isinstance(reader, Response):
        return reader
    view = request.args.get("view", "list")
    if view not in ["list", "grid"]:
        view = "list"
    return ui.UI.browse(reader.title, reader.search, reader.entries, reader.links, url, reader.page, "browse", "view", "search", view, reader.facets)


@server.client.route("/view")
def entry():
    """The file entry page.
    
    Returns:
        A string containing HTML.
    """
    url : str = request.args["url"]
    reader = server.get_feed_reader(url, ui.UI.login(url, request.url, "store_auth"), 1)
    if isinstance(reader, Response):
        return reader
    entry = reader.entries.get(request.args["entry"], None)
    if entry is None:
        for e in reader.entries.values():
            if isinstance(e, opds.Reader):
                entry = e.entries.get(request.args["entry"], None)
                if entry is not None:
                    break
    server.refresh_convert_tools()
    return ui.UI.entry(entry, "thumbnail", "download", server.calibre is not None)


@server.client.route("/download", methods=["GET", "POST"])
def download():
    """The download request.
    
    Returns:
        An HTTP response.
    """
    if request.method == "GET":
        filename : str = request.args["file"]
        data = json.loads(request.args["src"])
        url : str = data["url"]
        ext : str = data["ext"]
        download_ext = _download_extension(ext)
        credentials = server.get_credentials(url, ui.UI.login(url, request.url, "store_auth"))
        if isinstance(credentials, Response):
            return credentials
        username, password = credentials
        r = requests.get(
            url,
            auth=(username, password),
            stream=True,
            timeout=app.HTTP_TIMEOUT
        )
        r.raise_for_status()
        return Response(
            r.iter_content(chunk_size=8192),
            headers={
                "Content-Type": r.headers.get(
                    "Content-Type",
                    "application/octet-stream"
                ),
                "Content-Disposition": f'attachment, filename="{filename}.{download_ext}"'
            }
        )
    else:
        # POST: conversion download
        data = json.loads(request.form["src"])
        url : str = data["url"]
        native_format : str = data["ext"]
        filename : str = request.form["file"]
        output_format : str = request.form.get("dst", None)
        if output_format in [None, ""]:
            return redirect(f"/download?{urlencode({"src" : request.form["src"], "file" : filename})}")
        else:
            output_format = output_format.lower()
        download_ext = _download_extension(output_format)

        credentials = server.get_credentials(
            url,
            ui.UI.login(url, request.url, "store_auth")
        )
        if isinstance(credentials, Response):
            return credentials

        username, password = credentials

        input_path : str | None = None
        output_path : str | None = None
        try:
            # Download original file
            with tempfile.NamedTemporaryFile(
                suffix=f".{native_format}",
                delete=False
            ) as input_file:
                input_path = input_file.name
                _download_conversion_input(url, (username, password), input_file)

            if server.calibre is None:
                _cleanup_file(input_path)
                return Response("Conversion unavailable", status=503)

            output_file = tempfile.NamedTemporaryFile(
                suffix=f".{output_format}",
                delete=False
            )
            output_path = output_file.name
            output_file.close()

            subprocess.run(
                [server.calibre, input_path, output_path],
                check=True,
                timeout=app.CONVERSION_TIMEOUT
            )
        except ConversionInputTooLarge:
            _cleanup_file(input_path)
            _cleanup_file(output_path)
            return Response("Conversion source is too large", status=413)
        except requests.RequestException:
            _cleanup_file(input_path)
            _cleanup_file(output_path)
            return Response("Unable to download conversion source", status=502)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError, OSError):
            _cleanup_file(input_path)
            _cleanup_file(output_path)
            return Response("Conversion failed", status=502)

        @after_this_request
        def cleanup(response):
            try:
                os.remove(input_path)
            except FileNotFoundError:
                pass

            if output_path != input_path:
                try:
                    os.remove(output_path)
                except FileNotFoundError:
                    pass

            return response

        return send_file(
            output_path,
            as_attachment=True,
            download_name=f"{filename}.{download_ext}"
        )


@server.client.route("/thumbnail")
def thumbnail():
    """The thumbnail request.
    
    Returns:
        An HTTP reqiest.
    """
    url : str = request.args["url"]
    credentials = server.get_credentials(url, ui.UI.login(url, request.url, "store_auth"))
    if isinstance(credentials, Response):
        return credentials
    username, password = credentials
    r = requests.get(
        url,
        auth=(username, password),
        stream=True,
        timeout=app.HTTP_TIMEOUT
    )
    r.raise_for_status()
    return Response(
        r.iter_content(chunk_size=8192),
        content_type=r.headers.get("Content-Type", "image/jpeg")
    )


@server.client.route("/add_server", methods=["POST"])
def add_server():
    """Adds a server to the server list. Returns to the server browser page.
    
    Returns:
        A string containing HTML.
    """
    server.add_server(request.form["url"])
    return ui.UI.servers(server.get_servers(), "browse", "add_server", "remove_server")


@server.client.route("/remove_server", methods=["POST"])
def remove_server():
    """Removes a server from the server list. Returns to the server browser page.
    
    Returns:
        A string containing HTML.
    """
    server.remove_server(request.form["server"])
    return ui.UI.servers(server.get_servers(), "browse", "add_server", "remove_server")


@server.client.route("/store_auth", methods=["POST"])
def store_auth():
    """Triggers storage of manually input user credentials then goes to the next specified URL.

    Returns:
        A string containing HTML.
    """
    url : str = request.form["url"]
    next_url : str = request.form["next"]
    base_url : str = app.App._get_base_server_url(url)
    server.store_in_session(f'{base_url}:username', request.form["username"] if "username" in request.form else None)
    server.store_in_session(f'{base_url}:password', request.form["password"] if "password" in request.form else None)
    return redirect(next_url)


@server.client.route("/search", methods=["POST"])
def search():
    """Constructs the search URL and redirects to browse.

    Returns:
        A redirect.
    """
    query : str = request.form["query"]
    url : str = request.form["url"]
    template_type : str = request.form["template_type"]
    search : opds.Search = opds.Search(url, template_type, "")
    view = request.form.get("view", "list")
    return redirect(f'/browse?{urlencode({"url":search.url(query), "view":view})}')


def run_development_server():
    """Runs Flask's development server for local development only."""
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
    server.client.run(host=args.host, port=args.port)


if __name__ == "__main__":
    run_development_server()
