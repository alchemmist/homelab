"""Short, non-configurable Moscow→public HOME trial; not a persistent VPN service."""

import asyncio

LISTEN = ("10.250.0.40", 19449)
PEER = "10.250.0.2"
HOME = ("109.173.40.247", 443)


async def copy(source, destination):
    while chunk := await source.read(16384):
        destination.write(chunk)
        await destination.drain()
    destination.write_eof()


async def main():
    active = set()

    async def accept(client, downstream):
        upstream = None
        task = asyncio.current_task()
        try:
            if downstream.get_extra_info("peername")[0] != PEER or len(active) >= 4:
                return
            active.add(task)
            async with asyncio.timeout(12):
                server, upstream = await asyncio.wait_for(asyncio.open_connection(*HOME), 3)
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
        await asyncio.sleep(45)


if __name__ == "__main__":
    asyncio.run(main())
