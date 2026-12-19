"""Run the archived wcapi tools on a local market snapshot over stdio."""
import asyncio
import gzip
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
# Import the same wcapi source that the operator supplies as the working tree.
sys.path.insert(0, str(HERE / 'wcapi.zip' / 'wcapi' / 'src'))

from wcapi.config import ApiUser
from wcapi.db.session import make_engine, make_sessionmaker
from wcapi.mcp import create_mcp_server
from wcapi.mcp.auth import _current_sessionmaker, _current_user


async def main():
    with TemporaryDirectory() as temp:
        path = Path(temp) / 'market.db'
        with gzip.open(HERE / 'market.db.gz', 'rb') as src, path.open('wb') as dst:
            shutil.copyfileobj(src, dst)
        engine = make_engine(f'sqlite+aioturso:///{path}')
        # Stdio has no HTTP headers. Bind a local reader to this one process.
        user = _current_user.set(ApiUser(username='local', features={'MARKETS', 'DOCTRINES'}))
        session = _current_sessionmaker.set(make_sessionmaker(engine))
        try:
            await create_mcp_server().run_stdio_async()
        finally:
            _current_sessionmaker.reset(session)
            _current_user.reset(user)
            await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
