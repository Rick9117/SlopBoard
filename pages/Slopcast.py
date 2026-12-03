"""
The Slopcast page: a look at what's probably next.

Like the Date range page, but pointed forward instead of back. Pick "Next day"
or "Next week" and it shows how much time you'll likely spend, split across your
usual categories.

This page leans on slopcast.py, an optional add-on. If that file isn't there (or
scikit-learn isn't installed), the page says so and the rest of the dashboard
carries on as normal. Predictions can also be switched off in Settings.
"""

import altair as alt
import pandas as pd
import streamlit as st

from core import common, categories

# Try to load the forecasting add-on. It's optional, so a missing file or a
# missing scikit-learn shouldn't take the page (or the dashboard) down.
try:
    import slopcast
    forecast_ready = True
    missing_module = ""
    forecast_problem = ""
except Exception as exc:
    forecast_ready = False
    # Which import failed: "slopcast" if the add-on file itself is gone, or the
    # name of a package it needs (e.g. "sklearn") if that isn't installed.
    missing_module = getattr(exc, "name", "") or ""
    forecast_problem = str(exc)


def category_chart(per_category: pd.Series) -> alt.Chart:
    """Horizontal bars of predicted hours per category, each in its own colour."""
    frame = pd.DataFrame({
        "Category": list(per_category.index),
        "Hours": (per_category.to_numpy() / 60).round(2),
        "Time": [common.fmt_minutes(m) for m in per_category.to_numpy()],
    })
    # Keep each category's own colour (same map the other pages use).
    names = list(frame["Category"])
    colours = [categories.color_for_category(c) for c in names]

    return (
        alt.Chart(frame)
        .mark_bar(cornerRadiusTopRight=4, cornerRadiusBottomRight=4)
        .encode(
            x=alt.X("Hours:Q", axis=alt.Axis(title="Hours", tickMinStep=1, format="d")),
            y=alt.Y("Category:N", sort="-x", axis=alt.Axis(title=None)),
            color=alt.Color("Category:N",
                            scale=alt.Scale(domain=names, range=colours),
                            legend=None),
            tooltip=[alt.Tooltip("Category:N", title="Category"),
                     alt.Tooltip("Time:N", title="Predicted")],
        )
        .properties(height=min(44 * len(frame), 360))
    )


def daily_chart(week: pd.Series) -> alt.Chart:
    """One bar per predicted day for the week ahead (hours on the axis, 0-24)."""
    frame = pd.DataFrame({
        "Label": [d.strftime("%a %d") for d in week.index],      # e.g. "Thu 27"
        "Minutes": [min(float(m), 1440) for m in week.to_numpy()],
    })
    frame["Hours"] = (frame["Minutes"] / 60).round(2)
    frame["Time"] = [common.fmt_minutes(m) for m in frame["Minutes"]]
    labels = list(frame["Label"])

    return (
        alt.Chart(frame)
        .mark_bar(color="#10B981", cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
        .encode(
            x=alt.X("Label:N", sort=labels, axis=alt.Axis(labelAngle=0, title=None)),
            y=alt.Y("Hours:Q", scale=alt.Scale(domain=[0, 24]),
                    axis=alt.Axis(title="Hours", values=list(range(0, 25, 4)))),
            tooltip=[alt.Tooltip("Label:N", title="Day"),
                     alt.Tooltip("Time:N", title="Predicted")],
        )
        .properties(height=300)
    )


def accuracy_chart(curve: pd.DataFrame, x_title: str) -> alt.Chart:
    """Line of the accuracy rating against how much data the model learned from."""
    base = alt.Chart(curve).encode(
        x=alt.X("period:Q", axis=alt.Axis(title=x_title, tickMinStep=1, format="d")),
        y=alt.Y("accuracy:Q", scale=alt.Scale(domain=[0, 100]),
                axis=alt.Axis(title="Accuracy rating")),
        tooltip=[alt.Tooltip("period:Q", title=x_title),
                 alt.Tooltip("accuracy:Q", title="Accuracy")],
    )
    return (base.mark_line(color="#10B981")
            + base.mark_point(color="#10B981", filled=True, size=55)).properties(height=260)


@st.cache_data(show_spinner=False)
def accuracy_curve(table: pd.DataFrame, by: str) -> pd.DataFrame:
    """Cached learning curve, so switching views doesn't retrain it every time."""
    return slopcast.learning_curve(table, by)


@st.cache_data(show_spinner=False)
def typical_error(table: pd.DataFrame) -> float:
    """Cached backtest error (minutes), so it isn't recomputed on every rerun."""
    model_error, _ = slopcast.backtest(table)
    return model_error


# --- Load data ---
folder = st.session_state.get("slopper_folder", str(common.DEFAULT_SLOPPER_FOLDER))
data, used_sample = common.get_data(folder)

st.title("Slopcast")
st.caption("What your next day or week might look like")

# Respect the Settings switch: if predictions are off, there's nothing to show.
if not common.load_setting("slopcast_enabled", True):
    st.info("Slopcast predictions are turned off. You can switch them back on in "
            "**Settings**.")
    common.sidebar_status(data, used_sample, folder)
    st.stop()

# Without the add-on there's nothing to predict. If the file itself is missing,
# say so loudly in red; if it's only a missing package, point at the install.
if not forecast_ready:
    if missing_module == "slopcast":
        st.markdown(
            "<div style='color:#F87171;font-weight:700;font-size:1.15rem;'>"
            "slopcast.py is required for this page, and it wasn't found."
            "</div>",
            unsafe_allow_html=True,
        )
        st.caption("Put slopcast.py back in the SlopBoard folder to see predictions.")
    else:
        st.info(
            "The forecasting add-on couldn't load. If scikit-learn isn't installed "
            "yet, add it:\n\n```\npip install scikit-learn\n```"
        )
        st.caption(f"Reason: {forecast_problem}")
    common.sidebar_status(data, used_sample, folder)
    st.stop()

if used_sample:
    st.warning("No real data yet, so these predictions are based on **sample data**.")

# --- Build the daily history and train on it ---
history = data.assign(day=data["date"].dt.normalize())
daily = slopcast.daily_totals(history)
table = slopcast.training_table(daily)

# A forest needs a couple of weeks of days before its guesses mean anything.
if len(table) < 14:
    st.info("Not enough history yet - come back after about two weeks of tracking.")
    common.sidebar_status(data, used_sample, folder)
    st.stop()

model = slopcast.load_or_train(table)            # trained monthly, saved to disk
model_error = typical_error(table)               # average error, in minutes
mix = slopcast.category_mix(history)             # recent share per category

# --- Toggle: tomorrow, or the whole week ahead ---
horizon = st.radio("Predict", ["Next day", "Next week"], horizontal=True)

if horizon == "Next day":
    predicted = slopcast.forecast_tomorrow(daily, model)
    per_category = (mix * predicted).sort_values(ascending=False)
    slop_minutes = predicted * mix.get(categories.SLOP, 0.0)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Predicted total", common.fmt_minutes(predicted))
    col2.metric("Top category", per_category.index[0],
                common.fmt_minutes(per_category.iloc[0]))
    col3.metric("Predicted slop", common.fmt_minutes(slop_minutes))
    col4.metric("Typical error", f"± {common.fmt_minutes(model_error)}")

    st.subheader("Where the time might go tomorrow")
    st.altair_chart(category_chart(per_category), width="stretch")

else:
    week = slopcast.forecast_next_days(daily, model, 7)
    total = week.sum()
    busiest = week.idxmax()
    per_category = (mix * total).sort_values(ascending=False)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Total next 7 days", common.fmt_minutes(total))
    col2.metric("Daily average", common.fmt_minutes(total / 7))
    col3.metric("Busiest day", busiest.strftime("%A"),
                common.fmt_minutes(week.max()))
    col4.metric("Typical error", f"± {common.fmt_minutes(model_error)}/day")

    st.subheader("Predicted activity per day")
    st.altair_chart(daily_chart(week), width="stretch")

    st.subheader("Where the time might go")
    st.altair_chart(category_chart(per_category), width="stretch")

# A plain-English reminder that this is a guess, not a schedule.
st.caption(
    "These are estimates from a simple model trained on your own history. The "
    "category split follows your last couple of weeks, and days further out are "
    "rougher guesses than tomorrow."
)
st.caption(
    "The model needs more data to be more accurate - the longer SlopBoard has "
    "been tracking, the better these predictions get."
)

# --- Technical aspect: how accuracy grows with more data ---
with st.expander("Technical aspect: accuracy as data grows"):
    st.caption(
        "Each point trains the model on more of your history and scores it on "
        "your most recent weeks. It climbs as the model learns your routine, and "
        "dips when your habits change a lot - but with enough data the trend is up."
    )
    grain = st.radio("Show by", ["Weekly", "Monthly"], horizontal=True)
    by = "week" if grain == "Weekly" else "month"
    x_title = "Weeks of data" if by == "week" else "Months of data"
    curve = accuracy_curve(table, by)
    if len(curve) < 2:
        st.caption("Not enough history for this view yet.")
    else:
        st.altair_chart(accuracy_chart(curve, x_title), width="stretch")

common.sidebar_status(data, used_sample, folder)
