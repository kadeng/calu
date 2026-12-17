import asyncio
from callbacks import Reporter, Probe
async def batch(job, output: Reporter, metrics: Probe):
    task = asyncio.create_task(job())
    task.add_done_callback(output.done)
    task.add_done_callback(metrics.done)
    return await task
