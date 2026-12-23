from __future__ import annotations
from dataclasses import dataclass, fields

# Maps restash.yml camelCase setting keys → Settings field names.
_PLUGIN_KEY_MAP = {
    "tasteHalfLifeDays": "taste_half_life_days",
    "cooldownDays": "cooldown_days",
    "freshWeight": "fresh_weight",
    "rediscoveryMaxDays": "rediscovery_max_days",
    "wildcardCount": "wildcard_count",
    "wildcardTopRank": "wildcard_top_rank",
    "wildcardPoolLow": "wildcard_pool_low",
    "wildcardPoolHigh": "wildcard_pool_high",
    "respectManualRatings": "respect_manual_ratings",
    "mirrorToRating100": "mirror_to_rating100",
    "mirrorPerformerRatings": "mirror_performer_ratings",
    "ignoreTierMaker": "ignore_tier_maker",
    "excludeTagName": "exclude_tag_name",
    "ignoredGenders": "ignored_genders",
    "missingHiddenTags": "missing_hidden_tags",
    "dryRun": "dry_run",
    "disablePluginsBeforeRun": "disable_plugins_before_run",
    "directHalfLifeDays": "direct_half_life_days",
    "perfScenesShrinkageK": "perf_scenes_shrinkage_k",
    "perfWeightScenes": "perf_w_scenes",
    "perfWeightAffinity": "perf_w_affinity",
    "perfWeightFresh": "perf_w_fresh",
    "perfWeightSupply": "perf_w_supply",
    "perfWeightNovelty": "perf_w_novelty",
    "jitterPeriodDays": "jitter_period_days",
    "minScoreChange": "min_score_change",
    "ratingModelWeight": "rating_model_weight",
    "championAffinityBonus": "champion_affinity_bonus",
}


@dataclass
class Settings:
    taste_half_life_days: float = 120.0
    cooldown_days: float = 14.0
    fresh_weight: float = 0.8
    # Wildcards: a fixed handful per day (not a library share), placed by rank just
    # under the top `wildcard_top_rank` real scenes so they surface at any scale.
    wildcard_count: int = 20
    wildcard_top_rank: int = 50
    respect_manual_ratings: bool = False
    mirror_to_rating100: bool = False
    # With the mirror on, performers' rating100 is left to HotOrNot, Tier Maker and
    # the user unless this is on too.
    mirror_performer_ratings: bool = False
    # Tier Maker placements count as the user's own ratings (tier_maker.py).
    ignore_tier_maker: bool = False
    exclude_tag_name: str = "[Restash: Exclude]"
    # Performers of these Stash genders are treated like the exclude tag
    # (comma-separated GenderEnum values; NONE disables).
    ignored_genders: str = "MALE"
    # StashDB scenes carrying any of these tags (by name or alias) are left out
    # of "Not in your library" (comma-separated; NONE shows everything).
    missing_hidden_tags: str = "Virtual Reality"
    dry_run: bool = True
    disable_plugins_before_run: bool = False
    # --- algorithm constants (spec §4 defaults), exposed for tuning ---
    o_event_value: float = 4.0
    play_event_value: float = 1.0
    abandonment_penalty: float = -0.5
    completion_floor: float = 0.25
    direct_scale: float = 6.0
    confidence_events: float = 5.0
    novelty_strength: float = 0.3
    novelty_half_life_days: float = 30.0
    rediscovery_max_days: float = 180.0
    just_watched_days: float = 2.0
    satiation_threshold: float = 0.25
    satiation_floor: float = 0.3
    satiation_window_days: float = 7.0
    jitter_amplitude: float = 0.06
    # Jitter is re-seeded once per period (not daily) so the bulk of the library
    # only reshuffles on period boundaries; 1 restores the old daily re-roll.
    jitter_period_days: float = 7.0
    wildcard_low_conf_max_events: int = 1
    wildcard_pool_low: float = 0.40
    wildcard_pool_high: float = 0.70
    favorite_affinity_bonus: float = 1.0
    favorite_percentile_floor: float = 0.75
    # HotOrNot tournament titles (its Hall of Fame) as a performer prior, like
    # favorites: the full bonus is approached as titles add up, and it halves
    # every champion_half_life_days since the last title. 0 turns it off.
    champion_affinity_bonus: float = 0.75
    champion_half_life_days: float = 180.0
    ingredient_w_perf: float = 0.45
    ingredient_w_tag: float = 0.35
    ingredient_w_studio: float = 0.10
    ingredient_w_quality: float = 0.10
    perf_w_scenes: float = 0.40
    perf_w_affinity: float = 0.20
    perf_w_fresh: float = 0.15
    perf_w_supply: float = 0.15
    perf_w_novelty: float = 0.10
    scene_rating_weight: float = 0.5
    abandonment_completion_max: float = 0.5
    perf_scenes_shrinkage_k: float = 5.0
    direct_half_life_days: float = 540.0
    rediscovery_bonus: float = 0.40
    # Share of the ingredients term taken from the model fitted to the user's own
    # ratings (rating_model.py), when it beats their average on held-out ratings.
    # 0 scores from the hand-weighted ingredients alone.
    rating_model_weight: float = 1.0
    # --- write-layer / operational settings (Phase 5) ---
    write_chunk_size: int = 100
    write_max_retries: int = 3
    write_backoff_base: float = 0.5
    write_limit: int = 0
    write_only_scene_ids: tuple[str, ...] = ()
    # Hysteresis: skip a write unless the stored score moved by at least this much
    # (wildcard promotions/demotions always write). 1 = write every change.
    min_score_change: float = 3.0

    def ignored_gender_set(self) -> frozenset[str]:
        """ignored_genders as Stash GenderEnum values ("transgender female" →
        TRANSGENDER_FEMALE); NONE or an empty list ignores no one."""
        out = set()
        for part in str(self.ignored_genders).split(","):
            value = "_".join(part.replace("-", " ").upper().split())
            if value and value != "NONE":
                out.add(value)
        return frozenset(out)

    def missing_hidden_tag_set(self) -> frozenset[str]:
        """missing_hidden_tags, lowercased for name/alias matching; NONE or an
        empty list hides nothing."""
        out = {part.strip().lower() for part in str(self.missing_hidden_tags).split(",")}
        return frozenset(out - {"", "none"})

    @property
    def mirrors_performers(self) -> bool:
        return self.mirror_to_rating100 and self.mirror_performer_ratings

    @classmethod
    def from_plugin_settings(cls, plugin_cfg: dict | None) -> "Settings":
        s = cls()
        if not plugin_cfg:
            return s
        bool_fields = {f.name for f in fields(cls) if f.type == "bool"}
        for plugin_key, field_name in _PLUGIN_KEY_MAP.items():
            if plugin_key not in plugin_cfg:
                continue
            value = plugin_cfg[plugin_key]
            if value is None or (isinstance(value, str) and value.strip() == ""):
                continue
            if field_name in bool_fields:
                value = bool(value)
            elif field_name in ("exclude_tag_name", "ignored_genders",
                                "missing_hidden_tags"):
                value = str(value)
            else:
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    continue
            setattr(s, field_name, value)
        return s
