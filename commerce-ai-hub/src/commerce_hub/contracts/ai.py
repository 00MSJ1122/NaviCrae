from typing import TypedDict, Any, Protocol


class ModelRequest(TypedDict):
    taskType: str
    promptRef: str
    outputSchemaRef: str
    mode: str
    messages: list[dict[str, str]]
    maxOutputTokens: int
    temperature: float
    cachePolicy: str


ModelEnvelope = dict[str, Any]
ModelCallBinding = dict[str, Any]


class StructuredModelGateway(Protocol):
    async def generate(self, request: ModelRequest, binding: ModelCallBinding) -> ModelEnvelope: ...
