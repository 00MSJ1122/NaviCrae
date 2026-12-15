"""Explicit approved Markdown publication packet, separate from teaching reference data."""
from typing import Literal
from pydantic import Field, field_validator, model_validator
from commerce_hub.contracts.assistant import AssistantModel
from commerce_hub.foundation.clock import parse_time


class PublishedDocument(AssistantModel):
    document_id: str = Field(min_length=1, max_length=128)
    document_type: Literal['HANDBOOK', 'PROCESS', 'POLICY', 'COMPLIANCE', 'FAQ']
    title: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=64)
    owner: str = Field(min_length=1, max_length=128)
    approved_by: str = Field(max_length=128)
    source_kind: Literal['BUSINESS', 'SYNTHETIC']
    review_status: Literal['DRAFT', 'APPROVED'] = 'APPROVED'
    source_filename: str | None = Field(default=None, max_length=255)
    effective_from: str
    effective_until: str
    verified_until: str
    supersedes: list[str] = Field(default_factory=list, max_length=100)
    required_roles: list[str] = Field(default_factory=list, max_length=30)
    section_roles: dict[str, list[str]] = Field(default_factory=dict, max_length=100)
    markdown: str = Field(min_length=1, max_length=500000)

    @field_validator('source_filename')
    @classmethod
    def valid_filename(cls, value):
        if value is not None and (
            not value.strip() or value != value.strip() or value in {'.', '..'}
            or any(char in value for char in ('/', '\\', ':'))
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError('source filename must be a basename without control characters')
        return value

    @model_validator(mode='after')
    def valid_publication(self):
        # Timezone must be explicit; host-local defaults do not establish policy validity.
        for value in (self.effective_from, self.effective_until, self.verified_until):
            if not (value.endswith('Z') or '+' in value[10:] or '-' in value[10:]):
                raise ValueError('explicit publication timezone required')
        if parse_time(self.effective_from) >= parse_time(self.effective_until):
            raise ValueError('invalid effective interval')
        if parse_time(self.effective_from) >= parse_time(self.verified_until):
            raise ValueError('verification expires before publication')
        if self.version in self.supersedes:
            raise ValueError('version cannot supersede itself')
        for role in [*self.required_roles, *(r for roles in self.section_roles.values() for r in roles)]:
            if not role.strip() or len(role) > 64:
                raise ValueError('invalid role')
        return self
