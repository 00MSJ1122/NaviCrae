from typing import ContextManager, Protocol
from sqlalchemy.orm import Session


class UnitOfWorkFactory(Protocol):
    def uow(self) -> ContextManager[Session]: ...
