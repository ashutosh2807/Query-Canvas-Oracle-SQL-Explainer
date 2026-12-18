"""
Mini Django - Async HTTP Server
===============================

Responsibilities:

- Accept TCP connections
- Read HTTP request
- Pass raw data to handler
- Send back HTTP response
"""

import asyncio
import os
from dotenv import load_dotenv

from core.handler import handle_request


# =========================================================
# Load Environment
# =========================================================

load_dotenv()

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", 8000))


# =========================================================
# Client Handler
# =========================================================

async def client_handler(reader, writer):
    try:
        max_request_bytes = 1_000_000
        data = await reader.read(8192)

        if not data:
            writer.close()
            await writer.wait_closed()
            return

        # TCP may split headers and bodies across packets. Read the complete
        # request body using Content-Length so larger SQL submissions survive.
        while b"\r\n\r\n" not in data and len(data) < 65536:
            chunk = await reader.read(8192)
            if not chunk:
                break
            data += chunk

        header_end = data.find(b"\r\n\r\n")
        if header_end >= 0:
            header_lines = data[:header_end].decode(errors="ignore").split("\r\n")[1:]
            content_length = 0
            for line in header_lines:
                if line.lower().startswith("content-length:"):
                    try:
                        content_length = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        content_length = max_request_bytes + 1
                    break

            if content_length > max_request_bytes:
                from core.response import HttpResponse
                response_bytes = HttpResponse(
                    "<h1>413 Payload Too Large</h1>", status=413
                ).to_http_bytes()
                writer.write(response_bytes)
                await writer.drain()
                return

            body_size = len(data) - header_end - 4
            while body_size < content_length:
                chunk = await reader.read(min(8192, content_length - body_size))
                if not chunk:
                    break
                data += chunk
                body_size += len(chunk)

        response_bytes = await handle_request(data)

        writer.write(response_bytes)
        await writer.drain()

    except Exception as e:
        print("Server Error:", e)

    finally:
        writer.close()
        await writer.wait_closed()


# =========================================================
# Server Runner
# =========================================================

async def run_server():
    server = await asyncio.start_server(
        client_handler,
        HOST,
        PORT
    )

    # Keep startup output compatible with Windows consoles using cp1252.
    print(f"Mini Django running at http://{HOST}:{PORT}")

    async with server:
        await server.serve_forever()


# =========================================================
# Entry Point
# =========================================================

if __name__ == "__main__":
    try:
        asyncio.run(run_server())
    except KeyboardInterrupt:
        print("\n🛑 Server stopped.")
