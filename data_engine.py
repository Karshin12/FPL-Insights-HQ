import pandas as pd
import numpy as np
import requests
import io
import os
import urllib3
from functools import lru_cache
from pulp import LpProblem, LpMaximize, LpVariable, lpSum, LpStatus, LpBinary

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

DATA_DIR = "data"
DATA_REPO = "https://raw.githubusercontent.com/olbauday/FPL-Core-Insights/main/data"
CURRENT_SEASON = "2026-2027"
TRAIN_SEASON = "2025-2026"
BASE_URL = f"{DATA_REPO}/{CURRENT_SEASON}/"
TOURNAMENT_PATH = "By%20Tournament/Premier%20League"

BASE_FEATURES = [
    "event_points_lag1", "event_points_avg3", "event_points_avg5", "historical_ppg",
    "minutes_lag1", "minutes_avg3", "minutes_avg5",
    "expected_goals_lag1", "expected_goals_avg3", "expected_goals_avg5",
    "expected_assists_lag1", "expected_assists_avg3", "expected_assists_avg5",
    "ict_index_lag1", "ict_index_avg3", "ict_index_avg5",
    "bps_lag1", "bps_avg3", "bps_avg5"
]
POSITION_FEATURES = ["pos_Defender", "pos_Forward", "pos_Goalkeeper", "pos_Midfielder"]
PLAYER_RATE_FEATURES = ["xg_per90_avg3", "xg_per90_avg5", "xa_per90_avg3", "xa_per90_avg5"]
TEAM_STRENGTH_FEATURES = [
    "goals_for_avg3", "goals_for_avg5", "goals_against_avg3", "goals_against_avg5",
    "xg_for_avg3", "xg_for_avg5", "xg_against_avg3", "xg_against_avg5"
]
OPPONENT_STRENGTH_FEATURES = [
    "opp_goals_for_avg3", "opp_goals_for_avg5", "opp_goals_against_avg3", "opp_goals_against_avg5",
    "opp_xg_for_avg3", "opp_xg_for_avg5", "opp_xg_against_avg3", "opp_xg_against_avg5"
]
MODEL_FEATURES = BASE_FEATURES + [
    "now_cost", "selected_by_percent", "chance_available",
    "fixture_count", "has_home_fixture", "is_double_gw"
] + POSITION_FEATURES + PLAYER_RATE_FEATURES + TEAM_STRENGTH_FEATURES + OPPONENT_STRENGTH_FEATURES

_MODEL_CACHE = None
_LATEST_PREDICTIONS_CACHE = None


def _clean_columns(df):
    df = df.copy()
    df.columns = [str(c).strip().lower().replace('ï»¿', '') for c in df.columns]
    return df


def _read_remote_csv(url, timeout=20):
    try:
        response = requests.get(url, timeout=timeout, verify=False)
        if response.status_code != 200:
            return None
        df = pd.read_csv(io.StringIO(response.text))
        return _clean_columns(df)
    except Exception:
        return None


def _gw_url(season, gw, filename):
    return f"{DATA_REPO}/{season}/{TOURNAMENT_PATH}/GW{gw}/{filename}"


def load_fpl_table(file_name):
    """Loads current-season CSV tables locally first, falling back to GitHub."""
    local_path = os.path.join(DATA_DIR, file_name)
    if os.path.exists(local_path):
        return pd.read_csv(local_path)
    url = f"{BASE_URL}{file_name}"
    response = requests.get(url, verify=False, timeout=20)
    if response.status_code != 200:
        raise Exception(f"Network error loading {file_name}")
    return pd.read_csv(io.StringIO(response.text))


def parse_price_value(val):
    if pd.isna(val) or val is None:
        return 4.5
    try:
        num = float(val)
        return round(num / 10.0, 1) if num > 25.0 else round(num, 1)
    except (ValueError, TypeError):
        return 4.5


def calculate_pre_gw1_predicted_pts(row):
    """Legacy fallback for players without enough rolling history for the Ridge model."""
    if row.get('status') in ['i', 's', 'u'] or row.get('chance_next_round', 100) == 0:
        return 0.0
    ppg = float(row.get('points_per_game', 0) or 0)
    ep_next = float(row.get('ep_next', 0) or 0)
    starts_per_90 = float(row.get('starts_per_90', 0) or 0)
    xg_per_90 = float(row.get('expected_goals_per_90', 0) or 0)
    xa_per_90 = float(row.get('expected_assists_per_90', 0) or 0)
    base_proj = (ppg * 0.45) + (ep_next * 0.35) + (starts_per_90 * 1.2) + (xg_per_90 * 0.8) + (xa_per_90 * 0.5)
    chance_factor = float(row.get('chance_next_round', 100)) / 100.0
    return round(max(0.0, base_proj * chance_factor), 2)


def _completed_gws(season):
    completed = []
    for gw in range(1, 39):
        stats = _read_remote_csv(_gw_url(season, gw, "player_gameweek_stats.csv"))
        fixtures = _read_remote_csv(_gw_url(season, gw, "fixtures.csv"))
        if stats is None or stats.empty or fixtures is None or fixtures.empty:
            continue
        if "finished" in fixtures.columns:
            finished = fixtures["finished"].astype(str).str.lower().isin(["true", "1"])
            if not finished.all():
                continue
        completed.append(gw)
    return completed


def _load_player_history(season, gws):
    frames = []
    for gw in gws:
        stats = _read_remote_csv(_gw_url(season, gw, "player_gameweek_stats.csv"))
        players = _read_remote_csv(_gw_url(season, gw, "players.csv"))
        if stats is None or stats.empty or players is None or players.empty:
            continue
        keep = [c for c in ["player_id", "team_code", "position"] if c in players.columns]
        context = players[keep].copy()
        stats["season"] = season
        stats["gw"] = gw
        context["season"] = season
        context["gw"] = gw
        merged = stats.merge(
            context,
            left_on=["season", "gw", "id"],
            right_on=["season", "gw", "player_id"],
            how="left"
        )
        frames.append(merged)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _load_fixture_rows(season, gws, completed_only=False):
    frames = []
    for gw in gws:
        fixtures = _read_remote_csv(_gw_url(season, gw, "fixtures.csv"))
        if fixtures is None or fixtures.empty:
            continue
        if completed_only and "finished" in fixtures.columns:
            mask = fixtures["finished"].astype(str).str.lower().isin(["true", "1"])
            fixtures = fixtures[mask].copy()
        if fixtures.empty:
            continue
        fixtures["season"] = season
        fixtures["gw"] = gw
        frames.append(fixtures)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _build_fixture_context(fixtures):
    if fixtures.empty:
        return pd.DataFrame()
    home = pd.DataFrame({
        "season": fixtures["season"], "gw": fixtures["gw"],
        "team_code": fixtures["home_team"], "opponent_code": fixtures["away_team"], "is_home": 1
    })
    away = pd.DataFrame({
        "season": fixtures["season"], "gw": fixtures["gw"],
        "team_code": fixtures["away_team"], "opponent_code": fixtures["home_team"], "is_home": 0
    })
    return pd.concat([home, away], ignore_index=True)


def _build_team_match_history(fixtures):
    if fixtures.empty:
        return pd.DataFrame()
    home = pd.DataFrame({
        "season": fixtures["season"], "gw": fixtures["gw"], "team_code": fixtures["home_team"],
        "goals_for": fixtures["home_score"], "goals_against": fixtures["away_score"],
        "xg_for": fixtures["home_expected_goals_xg"], "xg_against": fixtures["away_expected_goals_xg"]
    })
    away = pd.DataFrame({
        "season": fixtures["season"], "gw": fixtures["gw"], "team_code": fixtures["away_team"],
        "goals_for": fixtures["away_score"], "goals_against": fixtures["home_score"],
        "xg_for": fixtures["away_expected_goals_xg"], "xg_against": fixtures["home_expected_goals_xg"]
    })
    team_matches = pd.concat([home, away], ignore_index=True)
    for c in ["goals_for", "goals_against", "xg_for", "xg_against"]:
        team_matches[c] = pd.to_numeric(team_matches[c], errors="coerce")
    return team_matches.dropna(subset=["goals_for", "goals_against", "xg_for", "xg_against"])


def _add_player_features(df):
    df = df.copy().sort_values(["season", "id", "gw"]).reset_index(drop=True)
    numeric = ["event_points", "minutes", "expected_goals", "expected_assists", "ict_index", "bps", "now_cost", "selected_by_percent", "chance_of_playing_next_round"]
    for c in numeric:
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")

    lag_features = ["event_points", "minutes", "expected_goals", "expected_assists", "ict_index", "bps"]
    for col in lag_features:
        df[f"{col}_lag1"] = df.groupby(["season", "id"])[col].shift(1)
        for window in (3, 5):
            df[f"{col}_avg{window}"] = df.groupby(["season", "id"])[col].transform(
                lambda x, w=window: x.shift(1).rolling(w, min_periods=1).mean()
            )

    df["historical_ppg"] = df.groupby(["season", "id"])["event_points"].transform(
        lambda x: x.shift(1).expanding().mean()
    )
    df["prior_gw_count"] = df.groupby(["season", "id"]).cumcount()
    df["chance_available"] = df["chance_of_playing_next_round"].fillna(100.0)

    position_map = {"Defender": "pos_Defender", "Forward": "pos_Forward", "Goalkeeper": "pos_Goalkeeper", "Midfielder": "pos_Midfielder"}
    for label, col in position_map.items():
        df[col] = (df["position"] == label).astype(int)

    eps = 1e-6
    df["xg_per90_avg3"] = df["expected_goals_avg3"] * 90 / (df["minutes_avg3"] + eps)
    df["xg_per90_avg5"] = df["expected_goals_avg5"] * 90 / (df["minutes_avg5"] + eps)
    df["xa_per90_avg3"] = df["expected_assists_avg3"] * 90 / (df["minutes_avg3"] + eps)
    df["xa_per90_avg5"] = df["expected_assists_avg5"] * 90 / (df["minutes_avg5"] + eps)
    return df


def _team_strength_training(fixtures):
    matches = _build_team_match_history(fixtures)
    team_gw = matches.groupby(["season", "gw", "team_code"], as_index=False).agg(
        goals_for=("goals_for", "mean"), goals_against=("goals_against", "mean"),
        xg_for=("xg_for", "mean"), xg_against=("xg_against", "mean")
    ).sort_values(["season", "team_code", "gw"]).reset_index(drop=True)
    for col in ["goals_for", "goals_against", "xg_for", "xg_against"]:
        for window in (3, 5):
            team_gw[f"{col}_avg{window}"] = team_gw.groupby(["season", "team_code"])[col].transform(
                lambda x, w=window: x.shift(1).rolling(w, min_periods=1).mean()
            )
    return team_gw


def _attach_training_context(player_df, fixtures):
    fixture_context = _build_fixture_context(fixtures)
    fixture_agg = fixture_context.groupby(["season", "gw", "team_code"], as_index=False).agg(
        fixture_count=("opponent_code", "count"), home_fixture_count=("is_home", "sum")
    )
    fixture_agg["has_home_fixture"] = (fixture_agg["home_fixture_count"] > 0).astype(int)
    fixture_agg["is_double_gw"] = (fixture_agg["fixture_count"] > 1).astype(int)

    team_gw = _team_strength_training(fixtures)
    team_strength = team_gw[["season", "gw", "team_code"] + TEAM_STRENGTH_FEATURES].copy()

    opp_lookup = team_strength.rename(columns={
        "team_code": "opponent_code",
        **{c: f"opp_{c}" for c in TEAM_STRENGTH_FEATURES}
    })
    opp = fixture_context[["season", "gw", "team_code", "opponent_code"]].merge(
        opp_lookup, on=["season", "gw", "opponent_code"], how="left"
    )
    opp_cols = [f"opp_{c}" for c in TEAM_STRENGTH_FEATURES]
    opp_agg = opp.groupby(["season", "gw", "team_code"], as_index=False)[opp_cols].mean()

    out = player_df.merge(fixture_agg[["season", "gw", "team_code", "fixture_count", "has_home_fixture", "is_double_gw"]], on=["season", "gw", "team_code"], how="left")
    out = out.merge(team_strength, on=["season", "gw", "team_code"], how="left")
    out = out.merge(opp_agg, on=["season", "gw", "team_code"], how="left")
    return out


def _current_team_strength(completed_fixtures, season, target_gw):
    matches = _build_team_match_history(completed_fixtures)
    rows = []
    for team_code, g in matches.groupby("team_code"):
        g = g.sort_values("gw")
        row = {"season": season, "gw": target_gw, "team_code": team_code}
        for col in ["goals_for", "goals_against", "xg_for", "xg_against"]:
            row[f"{col}_avg3"] = g[col].tail(3).mean()
            row[f"{col}_avg5"] = g[col].tail(5).mean()
        rows.append(row)
    return pd.DataFrame(rows)


def _build_next_gw_rows(season, completed_gws, target_gw):
    history = _load_player_history(season, completed_gws)
    if history.empty:
        return pd.DataFrame()
    history = _add_player_features(history)
    latest = history.sort_values("gw").groupby("id", as_index=False).tail(1).copy()
    latest["gw"] = target_gw

    target_fixtures = _load_fixture_rows(season, [target_gw], completed_only=False)
    completed_fixtures = _load_fixture_rows(season, completed_gws, completed_only=True)
    if target_fixtures.empty:
        return pd.DataFrame()

    fixture_context = _build_fixture_context(target_fixtures)
    fixture_agg = fixture_context.groupby(["season", "gw", "team_code"], as_index=False).agg(
        fixture_count=("opponent_code", "count"), home_fixture_count=("is_home", "sum")
    )
    fixture_agg["has_home_fixture"] = (fixture_agg["home_fixture_count"] > 0).astype(int)
    fixture_agg["is_double_gw"] = (fixture_agg["fixture_count"] > 1).astype(int)

    current_strength = _current_team_strength(completed_fixtures, season, target_gw)
    opp_lookup = current_strength.rename(columns={
        "team_code": "opponent_code",
        **{c: f"opp_{c}" for c in TEAM_STRENGTH_FEATURES}
    })
    opp = fixture_context[["season", "gw", "team_code", "opponent_code"]].merge(
        opp_lookup, on=["season", "gw", "opponent_code"], how="left"
    )
    opp_cols = [f"opp_{c}" for c in TEAM_STRENGTH_FEATURES]
    opp_agg = opp.groupby(["season", "gw", "team_code"], as_index=False)[opp_cols].mean()

    out = latest.merge(fixture_agg[["season", "gw", "team_code", "fixture_count", "has_home_fixture", "is_double_gw"]], on=["season", "gw", "team_code"], how="left")
    out = out.merge(current_strength, on=["season", "gw", "team_code"], how="left")
    out = out.merge(opp_agg, on=["season", "gw", "team_code"], how="left")
    return out


def _fit_ridge_numpy(X, y, alpha=1.0):
    X = np.asarray(X, dtype=float)
    y = np.asarray(y, dtype=float)
    mean = X.mean(axis=0)
    scale = X.std(axis=0)
    scale[scale == 0] = 1.0
    Xs = (X - mean) / scale
    y_mean = y.mean()
    yc = y - y_mean
    coef = np.linalg.solve(Xs.T @ Xs + alpha * np.eye(Xs.shape[1]), Xs.T @ yc)
    return {"mean": mean, "scale": scale, "coef": coef, "intercept": y_mean}


def _predict_ridge_numpy(model, X):
    X = np.asarray(X, dtype=float)
    Xs = (X - model["mean"]) / model["scale"]
    return model["intercept"] + Xs @ model["coef"]


def _get_model_bundle():
    global _MODEL_CACHE
    if _MODEL_CACHE is not None:
        return _MODEL_CACHE

    gws = _completed_gws(TRAIN_SEASON)
    history = _load_player_history(TRAIN_SEASON, gws)
    fixtures = _load_fixture_rows(TRAIN_SEASON, gws, completed_only=True)
    if history.empty or fixtures.empty:
        raise RuntimeError("Unable to load historical training data")

    train = _attach_training_context(_add_player_features(history), fixtures)
    train = train[(train["prior_gw_count"] >= 5) & (train["minutes_avg3"] >= 30)].copy()

    rate_features = ["xg_per90_avg3", "xg_per90_avg5", "xa_per90_avg3", "xa_per90_avg5"]
    caps = {c: train[c].quantile(0.99) for c in rate_features}
    for c, cap in caps.items():
        train[c] = train[c].clip(upper=cap)

    train = train.dropna(subset=MODEL_FEATURES + ["event_points"]).copy()
    model = _fit_ridge_numpy(train[MODEL_FEATURES].values, train["event_points"].values, alpha=1.0)
    _MODEL_CACHE = {"model": model, "rate_caps": caps, "training_rows": len(train)}
    print(f"ML model ready: Ridge trained on {len(train)} historical player-GW rows.")
    return _MODEL_CACHE


def get_next_gw_predictions():
    """Returns validated Ridge next-GW predictions keyed by current-season player ID."""
    global _LATEST_PREDICTIONS_CACHE
    if _LATEST_PREDICTIONS_CACHE is not None:
        return _LATEST_PREDICTIONS_CACHE

    completed = _completed_gws(CURRENT_SEASON)
    if not completed:
        return {}, None
    target_gw = max(completed) + 1
    rows = _build_next_gw_rows(CURRENT_SEASON, completed, target_gw)
    if rows.empty:
        return {}, target_gw

    bundle = _get_model_bundle()
    for c, cap in bundle["rate_caps"].items():
        rows[c] = rows[c].clip(upper=cap)

    eligible = (rows["prior_gw_count"] >= 5) & (rows["minutes_avg3"] >= 30)
    complete = rows[MODEL_FEATURES].notna().all(axis=1)
    use_model = eligible & complete
    preds = np.full(len(rows), np.nan)
    if use_model.any():
        preds[use_model] = _predict_ridge_numpy(bundle["model"], rows.loc[use_model, MODEL_FEATURES].values)
    rows["ml_predicted"] = np.maximum(preds, 0.0)

    prediction_map = {
        int(row["id"]): round(float(row["ml_predicted"]), 2)
        for _, row in rows[use_model].iterrows()
        if pd.notna(row["id"]) and pd.notna(row["ml_predicted"])
    }
    _LATEST_PREDICTIONS_CACHE = (prediction_map, target_gw)
    print(f"Generated {len(prediction_map)} Ridge predictions for GW{target_gw}.")
    return _LATEST_PREDICTIONS_CACHE


def get_clean_fpl_data():
    """Current player data with Ridge next-GW predictions and legacy fallback."""
    try:
        s_df = _clean_columns(load_fpl_table("playerstats.csv"))
        p_df = _clean_columns(load_fpl_table("players.csv"))
        t_df = _clean_columns(load_fpl_table("teams.csv"))

        p_id = 'player_id' if 'player_id' in p_df.columns else p_df.columns[0]
        s_id = 'id' if 'id' in s_df.columns else s_df.columns[0]

        def map_pos(val):
            v = str(val).lower()
            if 'goal' in v or v == '1': return 'GK'
            if 'def' in v or v == '2': return 'DEF'
            if 'mid' in v or v == '3': return 'MID'
            if 'fwd' in v or 'forw' in v or v == '4': return 'FWD'
            return 'MID'

        pos_col = 'position' if 'position' in p_df.columns else p_df.columns[-1]
        p_df['pos_label'] = p_df[pos_col].apply(map_pos)
        if 'first_name' in p_df.columns and 'second_name' in p_df.columns:
            p_df['name'] = p_df['first_name'].astype(str) + " " + p_df['second_name'].astype(str)
        else:
            p_df['name'] = p_df.get('web_name', p_df.columns[1])
        if 'web_name' not in p_df.columns:
            p_df['web_name'] = p_df['name']

        if 'now_cost' in s_df.columns:
            cost_mapping = s_df.groupby(s_id)['now_cost'].last().reset_index()
            p_df = p_df.merge(cost_mapping, left_on=p_id, right_on=s_id, how='left')
            p_df['display_price'] = p_df['now_cost'].apply(parse_price_value)
        else:
            p_df['display_price'] = 4.5

        if 'code' in t_df.columns and 'short_name' in t_df.columns and 'team_code' in p_df.columns:
            p_df = p_df.merge(t_df[['code', 'short_name']], left_on='team_code', right_on='code', how='left')
            p_df['team_label'] = p_df['short_name'].astype(str).str.upper()
        else:
            p_df['team_label'] = p_df.get('team_code', 'TBC').astype(str).str.upper()
        p_df['team_label'] = p_df['team_label'].replace(['NAN', 'NONE', ''], 'TBC').fillna('TBC')

        stat_cols = [
            'chance_of_playing_next_round', 'status', 'news', 'selected_by_percent',
            'penalties_order', 'direct_freekicks_order', 'corners_and_indirect_freekicks_order',
            'goals_scored', 'assists', 'minutes', 'ict_index', 'expected_goals',
            'expected_assists', 'expected_goal_involvements', 'expected_goals_conceded',
            'form', 'bonus', 'bps', 'influence', 'creativity', 'threat', 'clean_sheets', 'saves',
            'total_points', 'points_per_game', 'ep_next', 'starts_per_90', 'expected_goals_per_90', 'expected_assists_per_90'
        ]
        avail_stats = [c for c in stat_cols if c in s_df.columns]
        if avail_stats:
            status_df = s_df.groupby(s_id)[avail_stats].last().reset_index()
            p_df = p_df.merge(status_df, left_on=p_id, right_on=s_id, how='left')

        p_df['chance_next_round'] = pd.to_numeric(p_df.get('chance_of_playing_next_round', 100), errors='coerce').fillna(100.0)
        p_df['status'] = p_df.get('status', 'a').fillna('a')
        p_df['news'] = p_df.get('news', '').fillna('')
        p_df['selected_by_percent'] = pd.to_numeric(p_df.get('selected_by_percent', 0.0), errors='coerce').fillna(0.0).round(1)
        for c in ['goals_scored', 'assists', 'minutes', 'bonus', 'bps', 'clean_sheets', 'saves']:
            p_df[c] = pd.to_numeric(p_df.get(c, 0), errors='coerce').fillna(0).astype(int)
        for c in ['ict_index', 'expected_goals', 'expected_assists', 'expected_goal_involvements', 'expected_goals_conceded', 'form', 'influence', 'creativity', 'threat']:
            p_df[c] = pd.to_numeric(p_df.get(c, 0.0), errors='coerce').fillna(0.0).round(2)
        p_df['gw_points'] = pd.to_numeric(p_df.get('total_points', 0), errors='coerce').fillna(0).astype(int)
        p_df['is_pen_taker'] = pd.to_numeric(p_df.get('penalties_order', 99), errors='coerce').fillna(99) == 1
        p_df['is_fk_taker'] = pd.to_numeric(p_df.get('direct_freekicks_order', 99), errors='coerce').fillna(99) == 1
        p_df['is_corner_taker'] = pd.to_numeric(p_df.get('corners_and_indirect_freekicks_order', 99), errors='coerce').fillna(99) == 1
        p_df['id'] = pd.to_numeric(p_df[p_id], errors='coerce').fillna(0).astype(int)

        prediction_map, target_gw = get_next_gw_predictions()
        p_df['prediction_source'] = 'legacy_fallback'
        p_df['predicted'] = p_df.apply(calculate_pre_gw1_predicted_pts, axis=1)
        ml_mask = p_df['id'].isin(prediction_map)
        p_df.loc[ml_mask, 'predicted'] = p_df.loc[ml_mask, 'id'].map(prediction_map)
        p_df.loc[ml_mask, 'prediction_source'] = 'ridge_model'
        p_df['prediction_gw'] = target_gw

        cols_to_export = [
            'id', 'name', 'web_name', 'team_label', 'pos_label', 'display_price',
            'gw_points', 'predicted', 'prediction_source', 'prediction_gw', 'status', 'chance_next_round', 'news',
            'selected_by_percent', 'goals_scored', 'assists', 'minutes', 'ict_index',
            'expected_goals', 'expected_assists', 'expected_goal_involvements', 'expected_goals_conceded',
            'form', 'bonus', 'bps', 'influence', 'creativity', 'threat', 'clean_sheets', 'saves',
            'is_pen_taker', 'is_fk_taker', 'is_corner_taker'
        ]
        output_records = p_df[cols_to_export].to_dict(orient='records')
        print(f"Generated current player data for GW{target_gw}; Ridge predictions: {int(ml_mask.sum())}.")
        return output_records
    except Exception as e:
        print(f"PIPELINE ERROR: {e}")
        return []

def get_optimal_fpl_squad():
    """
    Next-gameweek MILP optimizer.

    Maximizes predicted Ridge points for the starting XI and captain,
    with a small bench weight, subject to official FPL squad,
    formation, club and budget constraints.

    Only Ridge-eligible, available players with at least 1% ownership
    are considered by the optimizer.
    """
    try:
        # Fetch current player data with next-GW predictions
        players = get_clean_fpl_data()
        if not players:
            return {"lineup": [], "bench": [], "captain_name": "", "total_cost": 0, "total_predicted_pts": 0}

        df = pd.DataFrame(players)
        
        # Recommendation eligibility:
        # - not ruled out
        # - at least 1% ownership to reduce dead/non-playing assets
        # - validated Ridge prediction only
        df = df[(df['chance_next_round'] > 0) & (df['selected_by_percent'] >= 1.0) & (df['prediction_source'] == 'ridge_model')].reset_index(drop=True)
        N = len(df)

        prob = LpProblem("FPL_Next_GW_Optimization", LpMaximize)

        # Decision Variables
        squad_vars = [LpVariable(f"squad_{i}", cat=LpBinary) for i in range(N)]
        start_vars = [LpVariable(f"start_{i}", cat=LpBinary) for i in range(N)]
        captain_vars = [LpVariable(f"cap_{i}", cat=LpBinary) for i in range(N)]

        # --- RIDGE xPTS OPTIMIZATION OBJECTIVE ---
        # Maximize predicted next-GW points for the starting XI,
        # add the captain's predicted points again for captaincy,
        # and use a small bench weight so the remaining budget
        # prefers stronger substitutes.

        BENCH_WEIGHT = 0.05

        prob += lpSum([
            (start_vars[i] * df.loc[i, 'predicted']) +
            (captain_vars[i] * df.loc[i, 'predicted']) +
            (
                BENCH_WEIGHT
                * (squad_vars[i] - start_vars[i])
                * df.loc[i, 'predicted']
            )
            for i in range(N)
        ])

        # CONSTRAINT 1: Starter & Captain logical linkage
        for i in range(N):
            prob += start_vars[i] <= squad_vars[i]
            prob += captain_vars[i] <= start_vars[i]

        # CONSTRAINT 2: Total Counts (15 Squad, 11 Starters, 1 Captain)
        prob += lpSum([squad_vars[i] for i in range(N)]) == 15
        prob += lpSum([start_vars[i] for i in range(N)]) == 11
        prob += lpSum([captain_vars[i] for i in range(N)]) == 1

        # CONSTRAINT 3: Total Budget <= £100.0m
        prob += lpSum([squad_vars[i] * df.loc[i, 'display_price'] for i in range(N)]) <= 100.0

        # CONSTRAINT 4: Squad Position Caps (2 GK, 5 DEF, 5 MID, 3 FWD)
        prob += lpSum([squad_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'GK']) == 2
        prob += lpSum([squad_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'DEF']) == 5
        prob += lpSum([squad_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'MID']) == 5
        prob += lpSum([squad_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'FWD']) == 3

        # CONSTRAINT 5: Valid Starting XI Formations (1 GK, 3-5 DEF, 2-5 MID, 1-3 FWD)
        prob += lpSum([start_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'GK']) == 1
        prob += lpSum([start_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'DEF']) >= 3
        prob += lpSum([start_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'DEF']) <= 5
        prob += lpSum([start_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'MID']) >= 2
        prob += lpSum([start_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'MID']) <= 5
        prob += lpSum([start_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'FWD']) >= 1
        prob += lpSum([start_vars[i] for i in range(N) if df.loc[i, 'pos_label'] == 'FWD']) <= 3

        # CONSTRAINT 6: Max 3 players per Premier League team
        for team in df['team_label'].unique():
            prob += lpSum([squad_vars[i] for i in range(N) if df.loc[i, 'team_label'] == team]) <= 3

        # Solve the model
        prob.solve()

        print(f"🔍 PuLP Solver Status: {prob.status} ({LpStatus[prob.status]})")

        if LpStatus[prob.status] != 'Optimal':
            print("⚠️ WARNING: Solver did not find an optimal solution!")
            return {"lineup": [], "bench": [], "captain_name": "", "total_cost": 0, "total_predicted_pts": 0}
        
        starting_indices = [i for i in range(N) if start_vars[i].varValue == 1]
        squad_indices = [i for i in range(N) if squad_vars[i].varValue == 1]
        bench_indices = [i for i in squad_indices if i not in starting_indices]

        starting_xi_df = df.iloc[starting_indices].copy()
        bench_df = df.iloc[bench_indices].copy()

        # Identify Captain
        cap_index = [i for i in starting_indices if captain_vars[i].varValue == 1]
        cap_name = df.loc[cap_index[0], 'name'] if cap_index else starting_xi_df.sort_values('predicted', ascending=False).iloc[0]['name']

        total_cost = df.iloc[squad_indices]['display_price'].sum()
        
        raw_pts = starting_xi_df['predicted'].sum()
        cap_pts = df.loc[df['name'] == cap_name, 'predicted'].values[0] if cap_name in df['name'].values else 0
        total_predicted_pts = raw_pts + cap_pts

        return {
            "lineup": starting_xi_df.to_dict(orient='records'),
            "bench": bench_df.to_dict(orient='records'),
            "captain_name": cap_name,
            "total_cost": round(total_cost, 1),
            "total_predicted_pts": round(total_predicted_pts, 2)
        }

    except Exception as e:
        print(f"❌ OPTIMIZATION ERROR: {e}")
        return {"lineup": [], "bench": [], "captain_name": "", "total_cost": 0, "total_predicted_pts": 0}
    
if __name__ == "__main__":
    opt = get_optimal_fpl_squad()
    print(
        f"Optimal Squad Cost: £{opt['total_cost']}m | "
        f"Predicted Points: {opt['total_predicted_pts']} Pts"
    )