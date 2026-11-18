from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateProject(Strict):
    title: str | None = Field(default=None, max_length=160)
    prompt: str = Field(default="", max_length=24000)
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
    description: str = Field(default="DSP block", validation_alias=AliasChoices("description", "role"))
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
    value_type: Literal[
        "string",
        "integer",
        "number",
        "boolean",
        "null",
        "integer_array",
        "number_array",
        "complex_array",
    ]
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
    expected_epoch: int | None = Field(default=None, ge=1)
    operations: list[Operation] = Field(min_length=1, max_length=100)


class Position(Strict):
    x: float = Field(allow_inf_nan=False)
    y: float = Field(allow_inf_nan=False)


class Layout(Strict):
    ir_id: str
    positions: dict[str, Position] = Field(default_factory=dict)
    workspace: dict[str, Any] = Field(default_factory=dict)


class Execute(Strict):
    expected_epoch: int | None = Field(default=None, ge=1)
    action: Literal["simulate", "finalize"]
    base_ir_id: str
    experiment_id: str
    review_id: str
    retry: bool = False


RunDuration = Annotated[float, Field(gt=0, allow_inf_nan=False, strict=True)]


class FinalExecute(Strict):
    expected_epoch: int | None = Field(default=None, ge=1)
    base_ir_id: str
    experiment_id: str
    review_id: str
    duration_seconds: RunDuration | None = None
    completion_policy: Literal["auto", "eof", "window_close"] = "auto"


class HardwarePreflight(FinalExecute):
    pass


class HardwareApproval(HardwarePreflight):
    preflight_id: str
    confirmed: Literal[True]
    transmit_confirmed: bool = Field(default=False, strict=True)

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_boolean(cls, value):
        if value is not True:
            raise ValueError(
                "Hardware execution requires an explicit true confirmation"
            )
        return value


class HardwareRun(HardwarePreflight):
    preflight_id: str
    approval_id: str


class PlannerRunRequest(Strict):
    action: Literal["preflight", "run", "stop", "get"]
    session_id: str = Field(min_length=1, max_length=160)
    run_id: str | None = Field(default=None, pattern=r"^(execution|hardware-run)-[0-9a-f]{16}$")
    wait_policy: Literal["auto", "wait", "background"] = "auto"
    completion_policy: Literal["auto", "eof", "window_close"] = "auto"
    confirmation_id: str | None = Field(default=None, pattern=r"^run-[0-9a-f]{32}$")
    duration_seconds: RunDuration | None = None


class RunStop(Strict):
    run_id: str = Field(pattern=r"^(execution|hardware-run)-[0-9a-f]{16}$")


class QuestionReply(Strict):
    answers: list[list[str]]


class ApiConnection(Strict):
    provider_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    provider_name: str = Field(default="", max_length=160)
    base_url: str = Field(min_length=1, max_length=2048)
    model_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
    api_key: SecretStr | None = None

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value):
        value = value.strip().rstrip("/")
        try:
            parsed = urlsplit(value)
            _ = parsed.port
        except ValueError:
            raise ValueError("Enter a valid HTTP or HTTPS Base URL") from None
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or any(char.isspace() for char in value)
        ):
            raise ValueError(
                "Enter an HTTP or HTTPS Base URL without embedded credentials, query or fragment"
            )
        return value

    @field_validator("api_key")
    @classmethod
    def valid_key(cls, value):
        if value is not None:
            key = value.get_secret_value()
            if not key.strip() or len(key) > 16384 or "\n" in key or "\r" in key:
                raise ValueError("Enter a nonempty API key without line breaks")
        return value
