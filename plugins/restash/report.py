from __future__ import annotations
import models

_SCENE_TERMS = ["base", "ingredients", "rating_pred", "perf", "tag", "studio", "quality",
                "direct", "confidence", "fresh", "fresh_d", "novelty", "jitter"]
_PERF_TERMS = ["scenes", "affinity", "fresh", "supply", "novelty"]


def _fmt_terms(components: dict, keys: list[str]) -> str:
    parts = []
    for k in keys:
        v = components.get(k)
        if v is None:
            continue
        parts.append(f"{k}={v:.3f}" if isinstance(v, float) else f"{k}={v}")
    return " ".join(parts)


def format_scene_report(scores: dict[str, models.SceneScore],
                        titles: dict[str, str], top_n: int = 30) -> str:
    ranked = sorted(scores.values(), key=lambda s: s.restash_score, reverse=True)
    lines = [f"=== TOP {top_n} SCENES ==="]
    for s in ranked[:top_n]:
        wild = " [WILDCARD]" if s.wildcard else ""
        title = titles.get(s.id, s.id)
        lines.append(f"[{s.restash_score:3d}] {title}{wild} "
                     f"(raw={s.raw:.3f}, n_events={s.n_events})")
        lines.append(f"        {_fmt_terms(s.components, _SCENE_TERMS)}")
    return "\n".join(lines)


def format_performer_report(scores: dict[str, models.PerformerScore],
                            names: dict[str, str], top_n: int = 30) -> str:
    ranked = sorted(scores.values(), key=lambda p: p.restash_score, reverse=True)
    lines = [f"=== TOP {top_n} PERFORMERS ==="]
    for p in ranked[:top_n]:
        name = names.get(p.id, p.id)
        lines.append(f"[{p.restash_score:3d}] {name} (raw={p.raw:.3f})")
        lines.append(f"        {_fmt_terms(p.components, _PERF_TERMS)}")
    return "\n".join(lines)


def format_watched_diagnostic(rows: list[dict], summary: dict,
                              top_n: int = 20) -> str:
    """Read-only tuning diagnostic: how watched scenes (n_events>0) are scored,
    and whether the abandonment penalty is firing on high-completion scenes
    (the 'Stash reset resume_time to 0 after a full watch' signature)."""
    lines = ["=== WATCHED-SCENE DIAGNOSTIC (scenes with play/o history) ==="]
    lines.append(f"watched scenes (n_events>0): {summary['watched']}")
    lines.append(f"abandonment penalty fired on: {summary['penalty']} scenes")
    lines.append(f"  ...of which completion >= 0.70 "
                 f"(SUSPICIOUS — watched a lot but penalized): "
                 f"{summary['penalty_high_completion']}")
    lines.append(f"scenes with resume_time == 0.0 exactly: {summary['resume_zero']}")
    lines.append(f"  ...of which the penalty also fired "
                 f"(the 'reset-to-0-after-watch' signature): "
                 f"{summary['resume_zero_penalty']}")
    lines.append(f"--- TOP {top_n} WATCHED SCENES (by direct evidence) ---")
    for r in rows:
        pen = "YES" if r["penalty"] else "no"
        fresh_d = r["fresh_d"]
        fresh_d_s = f"{fresh_d:.1f}" if isinstance(fresh_d, float) else str(fresh_d)
        resume = r["resume_time"]
        resume_s = f"{resume:.1f}" if isinstance(resume, float) else str(resume)
        dur = r["file_duration"]
        dur_s = f"{dur:.0f}" if isinstance(dur, float) else str(dur)
        lines.append(f"[{r['score']:3d}] {r['title']} "
                     f"(plays={r['play_count']}, o={r['o_counter']}, "
                     f"n_events={r['n_events']})")
        lines.append(f"        fresh={r['fresh']:.3f} fresh_d={fresh_d_s} "
                     f"direct={r['direct']:.3f} confidence={r['confidence']:.3f} "
                     f"completion={r['completion']:.2f} "
                     f"resume={resume_s}/{dur_s} penalty={pen}")
    return "\n".join(lines)


def format_top30_tuning_checks(checks: dict, dormant_days: float = 90.0) -> str:
    lines = ["=== TOP-30 TUNING CHECKS ==="]
    lines.append(f"recently watched in top-30 (fresh_d < cooldown): "
                 f"{checks['recently_watched_top30']}/30")
    lines.append(f"dormant favorite scenes in top-30 (fresh_d >= {dormant_days:.0f}d and favorite performer): "
                 f"{checks['dormant_favorites_top30']}/30")
    lines.append(f"total misses in top-30 (unwatched and no favorite performer): "
                 f"{checks['total_misses_top30']}/30")
    return "\n".join(lines)


def format_rating_model(fitted: dict | None, weight: float) -> str:
    """How well the model fitted to the user's ratings predicts held-out ones."""
    lines = ["=== RATING MODEL (fitted to your own scene ratings) ==="]
    if not fitted:
        lines.append("not fitted (rating model weight is 0)")
        return "\n".join(lines)
    lines.append(f"ratings learned from: {fitted['n_rated']} "
                 f"(+ {fitted['n_pseudo']} watched-unrated scenes at 0.3 weight); "
                 f"weights: {len(fitted['weights'])}")
    cv = fitted.get("cv")
    if not cv:
        lines.append(f"holdout: needs {fitted['min_rated']} own scene ratings; "
                     f"not used until then")
        return "\n".join(lines)
    lines.append(f"holdout ({cv['folds']} folds, {cv['n']} ratings): "
                 f"MAE {cv['mae_model']:.3f}★ vs {cv['mae_base']:.3f}★ for your average "
                 f"({fitted['rated_mean']:.2f}★)")
    lines.append(f"within half a star: {cv['within_model']:.0%} vs {cv['within_base']:.0%}")
    if fitted["usable"]:
        lines.append(f"used: takes {weight:.0%} of each scene's ingredients term")
    else:
        lines.append("NOT used: it does not beat your average on held-out ratings")
    return "\n".join(lines)


def format_tiers(tiers: dict, scene_scores: dict, performer_scores: dict,
                 titles: dict[str, str], names: dict[str, str]) -> str:
    """What each Tier Maker placement counts as, next to the score it ended up with."""
    lines = ["=== TIER MAKER (your tiers, read as ratings) ==="]
    if not any(tiers.values()):
        lines.append("no tiers found")
        return "\n".join(lines)
    for kind, scores, labels in (("scenes", scene_scores, titles),
                                 ("performers", performer_scores, names)):
        lines.append(f"{kind}: {len(tiers[kind])}")
        for key, rating in sorted(tiers[kind].items(), key=lambda kv: -kv[1])[:30]:
            score = scores[key].restash_score if key in scores else "not scored"
            lines.append(f"  rated {rating:3d} -> score {score}  {labels.get(key, key)}")
    lines.append(f"studios: {len(tiers['studios'])} (nudge the studio affinity)")
    return "\n".join(lines)


def format_summary(n_scenes: int, n_performers: int, would_write: int,
                   skipped: int) -> str:
    return ("=== DRY RUN SUMMARY ===\n"
            f"scenes scored: {n_scenes}\n"
            f"performers scored: {n_performers}\n"
            f"writes that WOULD occur: {would_write}\n"
            f"writes that would be skipped (unchanged): {skipped}\n"
            "(dry run — nothing was written)")
