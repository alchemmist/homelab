"""Short, non-configurable Moscow-to-public HOME trial; not a persistent VPN service."""

import asyncio

LISTEN = ("10.250.0.40", 19449)
PEER = "10.250.0.2"
HOME = ("109.173.40.247", 443)
MAX_CHANNELS = 4
CHANNEL_ACCEPTANCE_WINDOW_SECONDS = 12
UPSTREAM_CONNECT_TIMEOUT_SECONDS = 3
TRIAL_DURATION_SECONDS = 45


async def copy(source: asyncio.StreamReader, destination: asyncio.StreamWriter) -> None:
    """Pump one direction of the relay until either side reaches EOF."""
    while chunk := await source.read(16384):
        destination.write(chunk)
        await destination.drain()
    destination.write_eof()


async def main() -> None:
    """Serve the bounded relay for one acceptance window and stop."""
    active: set[asyncio.Task[None]] = set()

    async def accept(client: asyncio.StreamReader, downstream: asyncio.StreamWriter) -> None:
        """Forward only the reviewed peer, closing refused transports too.

        The channel guard runs inside the try/finally so a rejected peer or a
        fifth contender still closes its transport instead of leaking it for
        the acceptance window. The two timeouts bound different phases on
        purpose: UPSTREAM_CONNECT_TIMEOUT_SECONDS bounds opening the HOME
        connection and CHANNEL_ACCEPTANCE_WINDOW_SECONDS bounds the whole
        per-channel accept-and-copy cycle, main's reviewed trial design.
        """
        upstream: asyncio.StreamWriter | None = None
        server: asyncio.StreamReader | None = None
        task = asyncio.current_task()
        assert task is not None
        try:
            if downstream.get_extra_info("peername")[0] != PEER or len(active) >= MAX_CHANNELS:
                return
            active.add(task)
            async with asyncio.timeout(CHANNEL_ACCEPTANCE_WINDOW_SECONDS):
                connected = await asyncio.wait_for(
                    asyncio.open_connection(*HOME), UPSTREAM_CONNECT_TIMEOUT_SECONDS
                )
                server, upstream = connected
                async with asyncio.TaskGroup() as group:
                    group.create_task(copy(client, upstream))
                    group.create_task(copy(server, downstream))
        except* (OSError, TimeoutError):
            pass
        finally:
            if upstream is not None:
                upstream.close()
            downstream.close()
            active.discard(task)

    async with await asyncio.start_server(accept, *LISTEN, backlog=4):
        await asyncio.sleep(TRIAL_DURATION_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
