"""
slopcast.py - a little screen-time forecaster for SlopBoard ("Slopcast").

This is an optional add-on. SlopBoard never imports it and doesn't need it, so
if you delete this file the dashboard keeps working exactly the same (the
Slopcast page just says the file is missing). It reads the data/slopboard.csv
that SlopBoard already writes and makes a rough guess at how much time you'll
spend tomorrow, then splits that guess across the categories you've been using
lately.

Run it from the SlopBoard folder:
    py slopcast.py                     # uses data/slopboard.csv
    py slopcast.py path/to/slopboard.csv

Needs two extra packages that the dashboard doesn't ship with:
    pip install pandas scikit-learn
"""

from __future__ import annotations

import pickle
import sys
import warnings
from datetime import date
from pathlib import Path

import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.metrics import mean_absolute_error
from sklearn.pipeline import Pipeline

# The columns the model actually learns from: the week of the year, yesterday's
# minutes, the same weekday last week, and the trailing 7-day average. I tried
# day-of-week and a weekend flag too, but they barely moved the needle, so they
# are left out to keep things simple.
FEATURES: list[str] = ["iso_week", "lag_1", "lag_7", "roll7"]

# How many recent days to look at when guessing the category split.
RECENT_DAYS: int = 14

# Where the trained model is cached so it isn't refit on every startup (see
# load_or_train). It's refreshed once a month.
MODEL_PATH: Path = Path(__file__).resolve().parent / "data" / "slopcast_model.pkl"


def load(csv_path: str | Path) -> pd.DataFrame:
    """Read slopboard.csv and tack on a plain 'day' column (no time of day)."""
    df = pd.read_csv(csv_path, parse_dates=["date"])
    df["day"] = df["date"].dt.normalize()
    return df


def daily_totals(df: pd.DataFrame) -> pd.DataFrame:
    """One row per calendar day with the total minutes used.

    Days with no activity are filled in with 0 so the lag features below still
    line up with the real calendar instead of skipping over gaps.
    """
    full_calendar = pd.date_range(df["day"].min(), df["day"].max(), freq="D")
    totals = df.groupby("day")["minutes"].sum().reindex(full_calendar, fill_value=0)
    totals.index.name = "day"
    return totals.to_frame("minutes")


def add_features(daily: pd.DataFrame) -> pd.DataFrame:
    """Add the model's input columns to the daily totals.

    lag_1 is yesterday, lag_7 is a week ago, roll7 is the average of the last 7
    days. All of them look backwards only, so we never peek at the future.
    """
    f = daily.copy()
    f["iso_week"] = f.index.isocalendar().week.astype(int)
    f["lag_1"] = f["minutes"].shift(1)
    f["lag_7"] = f["minutes"].shift(7)
    f["roll7"] = f["minutes"].shift(1).rolling(7, min_periods=1).mean()
    return f


def training_table(daily: pd.DataFrame) -> pd.DataFrame:
    """Features plus the answer we want to predict: the NEXT day's minutes.

    The final day has no "next day" to learn from, so it gets dropped. Early days
    with a missing lag are kept - the imputer in the pipeline fills those gaps.
    """
    f = add_features(daily)
    f["target"] = f["minutes"].shift(-1)
    return f.dropna(subset=["target"])


def train(table: pd.DataFrame) -> Pipeline:
    """Fit the forecaster on a training table and hand back the trained model.

    The imputer fills any missing feature value with the column median before the
    forest sees it, so a stray NaN - a gap in the data, or the early days that
    don't have a full week of history behind them yet - never trips things up.
    """
    model = Pipeline([
        ("impute", SimpleImputer(strategy="median")),
        ("model", RandomForestRegressor(n_estimators=300, random_state=0)),
    ])
    model.fit(table[FEATURES], table["target"])
    return model


def _read_model(path: Path) -> tuple[Pipeline, date] | None:
    """Load (model, date_trained) from a saved file, or None if it can't be read."""
    try:
        with open(path, "rb") as handle:
            saved = pickle.load(handle)
        return saved["model"], saved["trained"]
    except Exception:
        return None


def _write_model(model: Pipeline, trained_on: date, path: Path) -> None:
    """Save the model and the date it was trained, so we know when it's stale."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        pickle.dump({"model": model, "trained": trained_on}, handle)


def load_or_train(table: pd.DataFrame, path: Path = MODEL_PATH,
                  today: date | None = None) -> Pipeline:
    """Return a trained model, reusing a saved one and only retraining once a month.

    The first time SlopBoard runs in a new calendar month this fits a fresh model
    and saves it to `path`; for the rest of that month it just loads the saved one,
    so the model isn't refit on every startup. If the saved file is missing or
    can't be read, it trains a new one.
    """
    today = today or date.today()

    saved = _read_model(path)
    if saved is not None:
        model, trained_on = saved
        # Reuse it unless the calendar month has rolled over since it was trained.
        if (trained_on.year, trained_on.month) == (today.year, today.month):
            return model

    model = train(table)
    _write_model(model, today, path)
    return model


def backtest(table: pd.DataFrame) -> tuple[float, float]:
    """Sanity check: learn on the oldest 80% of days, test on the newest 20%.

    Returns the average error of the model and of a naive "tomorrow looks just
    like today" guess, both in minutes. If the model number isn't lower than the
    naive one, the model isn't earning its keep.
    """
    cut = int(len(table) * 0.8)
    train_part, test_part = table.iloc[:cut], table.iloc[cut:]

    model = train(train_part)
    model_guess = model.predict(test_part[FEATURES])
    # Naive baseline: just repeat yesterday. Fill the odd gap so it never crashes.
    naive_guess = test_part["lag_1"].fillna(test_part["lag_1"].median()).to_numpy()

    model_error = mean_absolute_error(test_part["target"], model_guess)
    naive_error = mean_absolute_error(test_part["target"], naive_guess)
    return model_error, naive_error


def accuracy_score(error: float, typical_day: float) -> float:
    """Turn an error in minutes into an easy 0-100 rating (higher is better).

    An error of zero scores 100; an error as big as a typical day scores 0. It's
    just a friendlier way to show the error, not a formal statistic.
    """
    if typical_day <= 0:
        return 0.0
    return max(0.0, 100.0 * (1 - error / typical_day))


def learning_curve(table: pd.DataFrame, by: str = "week") -> pd.DataFrame:
    """Measure how the accuracy score grows as the model gets more data.

    `by` is "week" or "month" and sets how far apart the points sit, so the curve
    reads week by week or month by month instead of day by day. The newest fifth
    of the days is held back as a fixed test set; the model trains on a growing
    slice of the older days and is scored against that same test set each time.
    Returns a frame with columns 'period' (weeks or months of data) and 'accuracy'.
    """
    step = 7 if by == "week" else 30            # days of data between points
    test_start = int(len(table) * 0.8)
    test = table.iloc[test_start:]
    if test.empty:
        return pd.DataFrame(columns=["period", "accuracy"])

    typical_day = table["target"].mean()        # a normal day, for the 0-100 rating

    rows = []
    # The first slice (a week or a month in) may have no lag_7 yet; the imputer
    # copes with that, so hush its "feature without observed values" notice.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        for period in range(1, test_start // step + 1):
            model = train(table.iloc[:period * step])
            error = mean_absolute_error(test["target"], model.predict(test[FEATURES]))
            rows.append({"period": period,
                         "accuracy": round(accuracy_score(error, typical_day), 1)})
    return pd.DataFrame(rows)


def forecast_tomorrow(daily: pd.DataFrame, model: Pipeline) -> float:
    """Predict tomorrow's total minutes from the most recent day we have data for."""
    latest_day = add_features(daily).iloc[[-1]][FEATURES]
    return float(model.predict(latest_day)[0])


def forecast_next_days(daily: pd.DataFrame, model: Pipeline, days: int = 7) -> pd.Series:
    """Predict the next `days` days, feeding each guess back in as it goes.

    Day two leans on day one's prediction, day three on day two, and so on. That
    means the further out it reaches the shakier it gets, so treat the later days
    as a rough sketch rather than a promise. Returns a date -> minutes series.
    """
    history = daily.copy()
    guesses: dict[pd.Timestamp, float] = {}
    for _ in range(days):
        next_day = history.index[-1] + pd.Timedelta(days=1)
        latest = add_features(history).iloc[[-1]][FEATURES]
        minutes = max(0.0, float(model.predict(latest)[0]))   # a day can't be negative
        guesses[next_day] = minutes
        history.loc[next_day, "minutes"] = minutes            # pretend it happened
    return pd.Series(guesses, name="minutes")


def category_mix(df: pd.DataFrame, recent_days: int = RECENT_DAYS) -> pd.Series:
    """Each category's share of time over the last `recent_days` days.

    This is just a proportion (sums to 1), used to split the single forecast
    number into a rough per-category guess.
    """
    cutoff = df["day"].max() - pd.Timedelta(days=recent_days)
    recent = df[df["day"] > cutoff]
    by_category = recent.groupby("category")["minutes"].sum()
    return (by_category / by_category.sum()).sort_values(ascending=False)


def find_csv(arg: str | None) -> Path:
    """Work out where slopboard.csv is: the path you passed, or data/ next to this file."""
    if arg:
        return Path(arg).expanduser()
    return Path(__file__).resolve().parent / "data" / "slopboard.csv"


def main() -> None:
    """Load the data, train, and print tomorrow's guess with a quick accuracy note."""
    csv_path = find_csv(sys.argv[1] if len(sys.argv) > 1 else None)
    if not csv_path.exists():
        print(f"Couldn't find slopboard.csv at: {csv_path}")
        print("Pass the path yourself: py slopcast.py path/to/slopboard.csv")
        return

    df = load(csv_path)
    daily = daily_totals(df)
    table = training_table(daily)

    # A random forest on a handful of days just memorises noise, so wait for ~2 weeks.
    if len(table) < 14:
        print("Not enough history yet - come back after about two weeks of tracking.")
        return

    model = train(table)
    predicted = forecast_tomorrow(daily, model)
    week = forecast_next_days(daily, model, 7)
    model_error, naive_error = backtest(table)

    print(f"Predicted screen time tomorrow: {predicted / 60:.1f} h ({predicted:.0f} min)")
    print(f"Predicted total over the next 7 days: {week.sum() / 60:.1f} h")
    print(f"Typical test error: {model_error:.0f} min, vs {naive_error:.0f} min for a naive guess")

    print(f"\nRough split, going by the last {RECENT_DAYS} days:")
    for category, share in category_mix(df).items():
        print(f"  {category:16} {predicted * share / 60:5.1f} h  ({share * 100:4.1f}%)")


if __name__ == "__main__":
    main()
