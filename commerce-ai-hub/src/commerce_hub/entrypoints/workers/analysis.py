import asyncio
import logging


log = logging.getLogger(__name__)


async def serve(executor, once=False):
    while True:
        try:
            worked = await executor.execute()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if once:
                raise
            # Record the failure without logging model requests or credentials.
            log.warning("Analysis worker interrupted (%s); retrying", type(exc).__name__)
            await asyncio.sleep(1)
            continue
        if once:
            return worked
        if not worked:
            await asyncio.sleep(1)


if __name__ == "__main__":
    from commerce_hub.bootstrap.container import Container

    asyncio.run(serve(Container().executor))
