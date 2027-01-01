"""Outbound v1 contracts. Pydantic comes with the optional MCP installation."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .reader import CHANNELS, SCHEMA, STATUS_SCHEMA
from .source_ids import ID_PATTERN


Channel = Literal[*CHANNELS]
Positive = Annotated[int, Field(gt=0)]
Nonnegative = Annotated[int, Field(ge=0)]
Timestamp = Annotated[str, Field(json_schema_extra={'format': 'date-time'})]
Text = Annotated[str, Field(max_length=12000)]


class _Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, hide_input_in_errors=True)


class Coverage(_Record):
    enabled: Nonnegative
    ok: Nonnegative
    failed: Nonnegative
    partial: Nonnegative
    waiting: Nonnegative
    pending: Nonnegative
    overdue: Nonnegative = Field(description='逾期统计与其他类别可能重叠。')
    verification: Nonnegative = Field(description='最近检查需验证的信源数，可与失败重叠。')
    unmatched: Nonnegative = Field(description='按名称授权但当前无匹配启用信源的名称数。')
    outside_window: Nonnegative = Field(description='心跳时处在监测时段外的信源数，正常休息不计逾期。')
    last_check: Timestamp | None
    last_success: Timestamp | None


class Status(_Record):
    schema_id: Literal[STATUS_SCHEMA] = Field(alias='schema')
    demo: bool
    sync_id: Annotated[str, Field(pattern=r'^[0-9a-f]{32}$')] | None
    state: Literal['ok', 'paused', 'idle', 'pending', 'degraded', 'stopped', 'failed', 'stale', 'unknown']
    observed_at: Timestamp | None
    coverage: Coverage | None


class Related(_Record):
    id: Positive
    revision: Positive
    channel: Channel
    source: str
    source_id: Annotated[str, Field(pattern=ID_PATTERN)] | Literal[''] = Field(
        default='', description='信源编号，无法回溯时为空字符串。')
    content_kind: Literal['title', 'summary', 'full']


class _Document(Related):
    reference: str = Field(pattern=r'^HUG-D[1-9][0-9]*-R[1-9][0-9]*$')
    category: str | None
    institution: str | None
    title: str
    url: str = Field(description='原始链接不可用或被过滤时为空字符串。')
    published: str | None = Field(description='来源提供的发布时间，明确时区时转为 UTC，可能只有日期或为空。')
    collected_at: Timestamp = Field(description='资料库首次收录时间。')
    updated_at: Timestamp = Field(description='资料库最近变动时间，用于时间筛选。')
    text_length: Nonnegative


class Preview(_Document):
    excerpt: str = Field(max_length=180)


class ExportItem(_Document):
    text: Text
    truncated: bool


class _Result(_Record):
    schema_id: Literal[SCHEMA] = Field(alias='schema')
    generated_at: Timestamp
    demo: bool
    channels: list[Channel]
    sources: list[str]
    notice: str


class DocumentChunk(_Result, _Document):
    text: Text
    offset: Nonnegative
    next_offset: Positive | None
    same_url: list[Related] = Field(max_length=10)


class _DescendingPage(_Result):
    has_more: bool
    next_before_revision: Positive | None


class SearchPage(_DescendingPage):
    items: list[Preview] = Field(max_length=30)


class WindowExport(_DescendingPage):
    since: Timestamp
    window_end: Timestamp | None = Field(default=None, description='旧版文件省略时取 generated_at。')
    items: list[ExportItem] = Field(max_length=500)


class _IncrementalPage(_Result):
    has_more: bool
    through_revision: Nonnegative
    next_after_revision: Nonnegative


class UpdatePage(_IncrementalPage):
    items: list[Preview] = Field(max_length=50)


class UpdateExport(_IncrementalPage):
    items: list[ExportItem] = Field(max_length=500)


def document_schema():
    # An empty incremental page can match both the MCP and JSON result shape.
    results = TypeAdapter(SearchPage | DocumentChunk | UpdatePage | WindowExport | UpdateExport)
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'title': SCHEMA,
            **results.json_schema(by_alias=True)}
