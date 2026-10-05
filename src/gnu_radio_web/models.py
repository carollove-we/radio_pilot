from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateProject(Strict):
    title: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=24000)
    template: str | None = None


class ProjectEdit(Strict):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    archived: bool | None = None


class Message(Strict):
    text: str = Field(min_length=1, max_length=24000)


class Endpoint(Strict):
    block: str
    port: str


class AddBlock(Strict):
    op: Literal["add_block"]
    block_id: str
    instance_id: str
    role: str = "DSP block"
    parameters: dict[str, Any] = Field(default_factory=dict)


class RemoveBlock(Strict):
    op: Literal["remove_block"]
    block_id: str


class SetParameter(Strict):
    op: Literal["set_parameter"]
    block_id: str
    parameter: str
    value: dict[str, Any]


class Connection(Strict):
    op: Literal["connect", "disconnect"]
    src: Endpoint
    dst: Endpoint


class SetVariable(Strict):
    op: Literal["set_variable"]
    variable_id: str
    value_type: Literal["string", "integer", "number", "boolean", "null"]
    value: Any


class RemoveVariable(Strict):
    op: Literal["remove_variable"]
    variable_id: str


Operation = Annotated[
    AddBlock | RemoveBlock | SetParameter | Connection | SetVariable | RemoveVariable,
    Field(discriminator="op"),
]


class GraphOperations(Strict):
    base_ir_id: str
    operations: list[Operation] = Field(min_length=1, max_length=100)


class Position(Strict):
    x: float = Field(allow_inf_nan=False)
    y: float = Field(allow_inf_nan=False)


class Layout(Strict):
    ir_id: str
    positions: dict[str, Position] = Field(default_factory=dict)
    workspace: dict[str, Any] = Field(default_factory=dict)


class Execute(Strict):
    action: Literal["simulate", "finalize"]
    base_ir_id: str
    experiment_id: str
    review_id: str


class FinalExecute(Strict):
    base_ir_id: str
    experiment_id: str
    review_id: str
    timeout_seconds: int = Field(default=30, ge=1, le=600)
    gui_duration_seconds: int = Field(default=10, ge=1, le=300)


class QuestionReply(Strict):
    answers: list[list[str]]


class ApiKey(Strict):
    provider_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    api_key: SecretStr

    @field_validator('api_key')
    @classmethod
    def key_is_nonempty(cls, value):
        key = value.get_secret_value()
        if not key.strip() or len(key) > 16384 or '\n' in key or '\r' in key:
            raise ValueError('Enter a nonempty API key without line breaks')
        return value
