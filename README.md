# FPL Insights HQ

FPL Insights HQ is a Fantasy Premier League analytics platform that predicts next-gameweek player points and generates optimized squads under official FPL constraints.

The project combines a machine-learning forecasting pipeline, mathematical squad optimization, and an interactive Flask/JavaScript dashboard.

### Live Application
[fpl-insights-hq.onrender.com](https://fpl-insights-hq.onrender.com)

---

## Overview

The platform uses historical player and fixture data to estimate expected points (xPts) for the upcoming gameweek.

A Ridge Regression model generates player-level forecasts using 49 engineered features covering recent performance, expected goals and assists, playing time, fixture context, team strength, opponent strength, availability and FPL metrics.

The resulting forecasts are passed to a PuLP mixed-integer optimization model that selects a 15-player squad, starting XI and captain while satisfying FPL budget, positional, formation and club constraints.

---

## Features

- **Next-Gameweek xPts** — Generates player-level expected-point forecasts for the upcoming gameweek.
- **Optimized Squad Recommendation** — Selects a 15-player squad, starting XI and captain using predicted points.
- **Lineup Builder** — Build and manage a squad visually while tracking budget and expected points.
- **Player-Level xPts Cards** — View individual model predictions directly on the pitch.
- **Advanced Player Filtering** — Filter and rank players by position, club, price and 15+ performance metrics.
- **Player Analytics** — Explore xG, xA, xGI, xGC, ICT Index, BPS, form, minutes and other FPL statistics.
- **Availability Handling** — Uses current player availability information when generating recommendations.
- **Team Planner** — Import an existing FPL squad and explore possible transfers, expected points and budget impact.
- **Fixture Context** — Displays upcoming opponents and fixture difficulty information.

---

## Prediction Pipeline

The forecasting pipeline currently uses the 2025/26 season for model training and the 2026/27 season for forward testing and live prediction.

### Feature Engineering

The model uses **49 features**, including:

- Rolling 3- and 5-gameweek player points
- Historical points per game
- Recent minutes and playing-time trends
- Expected goals (xG)
- Expected assists (xA)
- Per-90 xG and xA
- ICT Index
- Bonus Points System (BPS)
- Player price and ownership
- Availability
- Player position
- Fixture count and home-fixture context
- Team goals scored/conceded
- Team xG/xGA strength
- Opponent goals scored/conceded
- Opponent xG/xGA strength

All rolling player and team features are shifted so that only information available before the target gameweek is used.

---

## Model Validation

Seven regression models were compared using chronological validation, with **Ridge Regression** selected for the production pipeline.

On **763 unseen 2026/27 player-gameweek observations**, Ridge achieved an MAE of **2.217** and RMSE of **2.901**, improving on a historical points-per-game baseline by **11.3%** and **10.9%**, respectively.

The completed pipeline was also tested prospectively on GW9 and GW10 using predictions frozen before each gameweek. These live tests are used alongside MAE/RMSE to evaluate both forecasting quality and the system's ability to identify high-potential players for squad optimization.

---

## Squad Optimization

Player forecasts are passed to a **PuLP mixed-integer linear programming (MILP)** optimizer.

The objective maximizes expected points from:

- Starting XI
- Captain multiplier
- Small bench-strength weighting

while enforcing FPL constraints:

- £100.0m squad budget
- 15 total players
- 2 Goalkeepers
- 5 Defenders
- 5 Midfielders
- 3 Forwards
- Valid starting XI formation
- Maximum 3 players from one club
- Exactly one captain

Only eligible players with validated Ridge predictions are considered for optimized recommendations.

---

## Architecture

```text
Historical FPL Data
        |
        v
Data Cleaning & Feature Engineering
        |
        v
49-Feature Player / Fixture Dataset
        |
        v
Ridge Regression
        |
        v
Next-GW Player xPts
        |
        v
PuLP MILP Optimizer
        |
        v
15-Player Squad + Starting XI + Captain
        |
        v
Flask API
        |
        v
JavaScript / HTML Dashboard
```

---

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Languages** | Python, JavaScript |
| **Data Processing** | Pandas, NumPy |
| **Machine Learning** | Ridge Regression, Scikit-learn / NumPy modeling workflow |
| **Optimization** | PuLP, CBC MILP Solver |
| **Backend** | Flask |
| **Frontend** | HTML5, CSS3, JavaScript, Tailwind CSS |
| **Data Source** | FPL Core Insights |
| **Deployment** | Render |

---

## Dashboard

### Lineup Builder
Build a custom 15-player squad while tracking:

- Remaining £100m budget
- Starting-XI expected points
- Captaincy
- Position limits
- Club limits
- Individual player xPts

### Recommendation
Generate an optimized squad directly from the Ridge forecasts and PuLP optimization model.

The recommendation includes:

- Starting XI
- Captain
- Four substitutes
- Total squad cost
- Predicted gameweek points

### Planner
Import an existing FPL team using its Team ID and explore potential transfers while monitoring:

- Money in the bank
- Free transfers
- Transfer hits
- Expected points
- Upcoming fixtures

---

## Data Source

Player, fixture and match data are sourced from [FPL Core Insights](https://github.com/olbauday/FPL-Core-Insights) by [@olbauday](https://github.com/olbauday).

The repository provides structured historical and current-season FPL data used for feature engineering, model training and next-gameweek forecasting.

---

## Current Scope

Version 1 focuses specifically on **next-gameweek prediction and optimization**.

The current model does not attempt to predict exact high-scoring hauls or optimize transfers across multiple future gameweeks.

Future development will explore:

- 3-gameweek and 5-gameweek forecasting
- Multi-gameweek squad optimization
- Improved expected-minutes / appearance modeling
- Continued prospective gameweek evaluation
- Position-specific model diagnostics

---

## Disclaimer

FPL Insights HQ is an independent fan project and is not affiliated with the Premier League or Fantasy Premier League.
