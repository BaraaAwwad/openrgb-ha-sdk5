"""OpenRGB Effects plugin client (optional).

Ported from upstream ``openrgb-python`` with only import path adjustments.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Iterator, Union

from .. import utils
from .common import ORGBPlugin


class EffectPacketType(IntEnum):
    REQUEST_EFFECT_LIST = 0
    START_EFFECT = 20
    STOP_EFFECT = 21


@dataclass
class Effect:
    name: str
    description: str
    enabled: bool

    @classmethod
    def unpack(cls, data: Iterator[int], version: int, *args) -> "Effect":
        return cls(
            utils.parse_string(data),
            utils.parse_string(data),
            utils.parse_var("?", data),
        )


class EffectsPlugin(ORGBPlugin):
    version = 2
    pkt_type_enum = EffectPacketType

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.effects: list[Effect] = []

    def update(self):
        self.send_packet(EffectPacketType.REQUEST_EFFECT_LIST, request=True)
        self.comms.read()

    def recv(self, pkt_id, data: Iterator[int]):  # type: ignore[override]
        if self.sdk_version > 1:
            for _ in range(4):
                next(data)
        if pkt_id == EffectPacketType.REQUEST_EFFECT_LIST:
            self.effects = utils.parse_list(Effect, data, self.version)

    def _resolve(self, effect: Union[int, str, Effect]) -> Effect:
        if isinstance(effect, int):
            return self.effects[effect]
        if isinstance(effect, str):
            try:
                return next(
                    e for e in self.effects if e.name.lower() == effect.lower()
                )
            except StopIteration as err:
                raise ValueError(f"Effect `{effect}` not found") from err
        return effect

    def start_effect(self, effect: Union[int, str, Effect]):
        resolved = self._resolve(effect)
        self.send_packet(
            EffectPacketType.START_EFFECT, utils.pack_string(resolved.name)
        )

    def stop_effect(self, effect: Union[int, str, Effect]):
        resolved = self._resolve(effect)
        self.send_packet(
            EffectPacketType.STOP_EFFECT, utils.pack_string(resolved.name)
        )
