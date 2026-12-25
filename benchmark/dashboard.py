import io
from functools import partial

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

import analyze

PLATFORM_NAMES = [analyze.PLATFORM_LABELS[platform] for platform in analyze.PLATFORMS]
PLATFORM_SCALE = alt.Scale(domain=PLATFORM_NAMES, range=[analyze.PLATFORM_COLORS[platform] for platform in analyze.PLATFORMS])
CONFIG_NAMES = [f"{analyze.CACHE_LABELS[cache]}, {analyze.MODE_LABELS[mode].lower()}" for cache, mode in analyze.CONFIGS]
COMPONENT_LABELS = dict(analyze.OVERHEAD_COMPONENTS)
MAGNITUDE_LABELS = {"negligible": "Không đáng kể", "small": "Nhỏ", "medium": "Trung bình", "large": "Lớn"}
METRIC_LABELS = {analyze.TOTAL: "Tổng thời gian", analyze.FORMULA: "T_pipeline theo công thức"}
RESOURCE_GROUPS = {
    "Cả máy ảo": ("host_cpu_percent", "host_memory_used_mb"),
    "Runner và job": ("runner_cpu_percent", "runner_memory_mb"),
    "Jenkins controller": ("controller_cpu_percent", "controller_memory_mb"),
    "Docker Engine": ("docker_engine_cpu_percent", "docker_engine_memory_mb"),
    "Ứng dụng staging": ("staging_cpu_percent", "staging_memory_mb"),
}
STEP_GROUPS = ("unit-test", "static-analysis", "Các bước còn lại")
STEP_COLORS = (analyze.UNIT_TEST_COLOR, analyze.STATIC_ANALYSIS_COLOR, analyze.NEUTRAL)
LOCALE = {"number": {"decimal": ",", "thousands": ".", "grouping": [3], "currency": ["", ""]}}
AXIS_INK = "#444444"
FONT = "Source Sans, sans-serif"


@st.cache_data(show_spinner="Đang tính số liệu")
def compute_result(signature):
    result = analyze.analyze()
    return {"valid": result["valid"], "runs": result["runs"], "tables": result["tables"]}


def load_result():
    files = sorted(analyze.DATA_DIR.glob("*.csv")) + [analyze.BASE_DIR / "analyze.py"]
    return compute_result(tuple((path.name, path.stat().st_mtime_ns, path.stat().st_size) for path in files))


def config_name(cache, mode):
    return f"{analyze.CACHE_LABELS[bool(cache)]}, {analyze.MODE_LABELS[mode].lower()}"


def with_labels(table):
    table = table.copy()
    if "platform" in table:
        table["Nền tảng"] = table["platform"].map(analyze.PLATFORM_LABELS)
    if "cache" in table and "mode" in table:
        table["Cấu hình"] = [config_name(cache, mode) for cache, mode in zip(table["cache"], table["mode"])]
    return table


def with_text(table, value, digits, name="label"):
    return table.assign(**{name: [analyze.vietnamese_number(number, digits) for number in table[value]]})


def p_value_text(value):
    return "< 0,001" if value < 0.001 else analyze.vietnamese_number(value, 3)


def interval_text(low, high):
    return f"{analyze.vietnamese_number(low, 1)} đến {analyze.vietnamese_number(high, 1)}"


def show_table(table, digits=1):
    formats = {
        column: partial(analyze.vietnamese_number, digits=0 if pd.api.types.is_integer_dtype(table[column]) else digits)
        for column in table.select_dtypes("number").columns
    }
    st.dataframe(table.style.format(formats), hide_index=True, width="stretch", height="content")


def download(table, name):
    buffer = io.StringIO()
    analyze.write_csv(table, buffer)
    st.download_button("Tải bảng đầy đủ (CSV)", buffer.getvalue().encode("utf-8"), f"{name}.csv", "text/csv",
                       key=f"download_{name}")


def draw(chart, height, description):
    styled = (
        chart.properties(height=height)
        .configure(locale=LOCALE, font=FONT)
        .configure_view(stroke=None)
        .configure_axis(labelFontSize=13, titleFontSize=13, titleFontWeight="normal", labelColor=AXIS_INK,
                        titleColor=AXIS_INK, gridColor=analyze.GRID, domainColor="#c9c9c9", ticks=False, labelPadding=6,
                        labelLimit=260)
        .configure_legend(labelFontSize=13, symbolSize=120, orient="top", title=None)
    )
    st.altair_chart(styled, width="stretch", theme=None, alt=description)


def platform_color():
    return alt.Color("Nền tảng:N", scale=PLATFORM_SCALE, sort=PLATFORM_NAMES)


def grouped_bars(table, category, value, categories, axis_title, description, digits=1, limit=None, row_height=76):
    data = with_text(table.dropna(subset=[value]), value, digits)
    limit = limit or data[value].max() * 1.14
    base = alt.Chart(data).encode(
        y=alt.Y(f"{category}:N", sort=list(categories), scale=alt.Scale(domain=list(categories)), title=None),
        yOffset=alt.YOffset("Nền tảng:N", sort=PLATFORM_NAMES, scale=alt.Scale(domain=PLATFORM_NAMES)),
        x=alt.X(f"{value}:Q", title=axis_title, scale=alt.Scale(domain=[0, limit], nice=False), axis=alt.Axis(tickCount=6)),
        tooltip=[alt.Tooltip(f"{category}:N", title="Mục"), alt.Tooltip("Nền tảng:N"), alt.Tooltip("label:N", title=axis_title)],
    )
    marks = base.mark_bar(size=17, cornerRadiusEnd=4).encode(color=platform_color())
    text = base.mark_text(align="left", dx=5, fontSize=12, color=analyze.INK).encode(
        text=alt.Text("label:N"))
    draw(marks + text, row_height * len(categories) + 60, description)


def run_points(valid, metric, configs):
    data = with_labels(valid[["platform", "cache", "mode", "run_id", "run_index", metric]].rename(columns={metric: "seconds"}))
    data = data[data["Cấu hình"].isin(configs)]
    spread = 0.27
    center = data["Cấu hình"].map(list(configs).index) + (data["Nền tảng"].map(PLATFORM_NAMES.index) - 1) * spread
    jitter = np.random.default_rng(analyze.SEED).uniform(-0.05, 0.05, len(data))
    data = with_text(data.assign(center=center, position=center + jitter), "seconds", 1)
    medians = data.groupby(["Cấu hình", "Nền tảng", "center"], as_index=False)["seconds"].median()
    medians = with_text(medians.assign(left=medians["center"] - 0.075, right=medians["center"] + 0.075), "seconds", 1)
    labels = "[" + ", ".join(f"'{name}'" for name in configs) + "][datum.value]"
    horizontal = alt.Scale(domain=[-0.5, len(configs) - 0.5], nice=False)
    axis = alt.Axis(values=list(range(len(configs))), labelExpr=labels, grid=False)
    vertical = alt.Y("seconds:Q", title="Giây", scale=alt.Scale(zero=False, padding=12), axis=alt.Axis(tickCount=6))
    points = alt.Chart(data).mark_circle(size=70, opacity=0.9, stroke="white", strokeWidth=0.8).encode(
        x=alt.X("position:Q", title=None, scale=horizontal, axis=axis), y=vertical, color=platform_color(),
        tooltip=["Nền tảng:N", "Cấu hình:N", alt.Tooltip("run_index:Q", title="Lần chạy"),
                 alt.Tooltip("run_id:N", title="Mã lần chạy"), alt.Tooltip("label:N", title="Giây")])
    rules = alt.Chart(medians).mark_rule(strokeWidth=3, color=analyze.INK).encode(
        x=alt.X("left:Q", scale=horizontal), x2="right:Q", y=vertical,
        tooltip=["Nền tảng:N", "Cấu hình:N", alt.Tooltip("label:N", title="Trung vị (giây)")])
    text = alt.Chart(medians).mark_text(align="left", dx=5, fontSize=13, color=analyze.INK).encode(
        x=alt.X("right:Q", scale=horizontal), y=vertical, text=alt.Text("label:N"))
    draw(points + rules + text, 430, "Thời gian của từng lần chạy theo cấu hình và nền tảng, kèm trung vị")


def comparison_view(table, first_column):
    return pd.DataFrame({
        **first_column,
        "Trước (giây)": table["median_first_seconds"],
        "Sau (giây)": table["median_second_seconds"],
        "Giảm (giây)": table["difference_seconds"],
        "Giảm (%)": table["difference_percent"],
        "Khoảng tin cậy 95%": [interval_text(low, high) for low, high in zip(
            table["difference_ci_low_seconds"], table["difference_ci_high_seconds"])],
        "p (Holm)": table["p_holm"].map(p_value_text),
        "Có ý nghĩa": table["significant"].map({True: "Có", False: "Không"}),
        "Cliff's delta": [f"{analyze.vietnamese_number(delta, 2)} ({MAGNITUDE_LABELS[magnitude].lower()})"
                        for delta, magnitude in zip(table["cliffs_delta"], table["effect_magnitude"])],
    })


def overview_page():
    st.title("Kết quả benchmark CI/CD")
    st.write("Cùng một pipeline của Spring PetClinic chạy trên GitHub Actions, GitLab CI và Jenkins, mỗi nền tảng trên một máy ảo "
             "2 vCPU, 8 GB RAM. Mỗi cấu hình có 20 lần chạy, chưa tính lần warm-up.")
    result = load_result()
    valid, runs, tables = result["valid"], result["runs"], result["tables"]
    summary = with_labels(tables["summary"].query("metric == @analyze.TOTAL"))
    failed = int((runs["status"] != "success").sum())
    fastest = summary.loc[summary["median_seconds"].idxmin()]
    slowest = summary.loc[summary["median_seconds"].idxmax()]
    columns = st.columns(4)
    columns[0].metric("Lần chạy được phân tích", len(valid))
    columns[1].metric("Lần chạy hỏng", f"{failed} / {len(runs)}")
    columns[2].metric("Cấu hình nhanh nhất", f"{analyze.vietnamese_number(fastest['median_seconds'])} giây")
    columns[2].caption(f"{fastest['Nền tảng']}, {fastest['Cấu hình'].lower()}")
    columns[3].metric("Cấu hình chậm nhất", f"{analyze.vietnamese_number(slowest['median_seconds'])} giây")
    columns[3].caption(f"{slowest['Nền tảng']}, {slowest['Cấu hình'].lower()}")

    st.header("Tổng thời gian của 12 cấu hình")
    st.caption("Mỗi điểm là một lần chạy, vạch đen là trung vị. Trục dọc không bắt đầu từ 0.")
    run_points(valid, analyze.TOTAL, CONFIG_NAMES)
    show_table(pd.DataFrame({
        "Cấu hình": summary["Cấu hình"],
        "Nền tảng": summary["Nền tảng"],
        "Số lần": summary["n"],
        "Trung vị (giây)": summary["median_seconds"],
        "Độ lệch chuẩn (giây)": summary["sd_seconds"],
        "p95 (giây)": summary["p95_seconds"],
        "Nhỏ nhất (giây)": summary["min_seconds"],
        "Lớn nhất (giây)": summary["max_seconds"],
    }))
    download(tables["summary"], "summary")

    st.header("Lần chạy hỏng")
    st.caption("Các lần này đã được chạy lại và không tính vào thống kê.")
    failures = with_labels(tables["failures"])
    show_table(pd.DataFrame({
        "Nền tảng": failures["Nền tảng"],
        "Mã lần chạy": failures["run_id"],
        "Cấu hình": failures["Cấu hình"],
        "Bước hỏng": failures["failed_step"],
        "Lúc tạo (giờ Việt Nam)": pd.to_datetime(failures["created_at"], utc=True).dt.tz_convert(analyze.LOCAL_TIMEZONE).dt.strftime("%H:%M %d/%m/%Y"),
    }))
    download(tables["failures"], "failures")


def config_filters(key):
    left, right, other = st.columns(3)
    cache = left.segmented_control("Cache", [False, True], default=True, required=True, format_func=analyze.CACHE_LABELS.get, key=f"{key}_cache")
    mode = right.segmented_control("Kiểu chạy", analyze.MODES, default="sequential", required=True, format_func=analyze.MODE_LABELS.get,
                                   key=f"{key}_mode")
    return cache, mode, other


def platform_page():
    st.title("So sánh nền tảng")
    result = load_result()
    cache, mode, other = config_filters("platform")
    metric = other.segmented_control("Đại lượng", list(METRIC_LABELS), default=analyze.TOTAL, required=True, format_func=METRIC_LABELS.get,
                                  key="platform_metric")
    if metric == analyze.FORMULA and mode == "parallel":
        st.info("Ở kiểu song song, công thức cộng cả hai bước chạy cùng lúc nên lớn hơn thời gian thực tế.")
    tables = result["tables"]
    name = config_name(cache, mode)
    left, right = st.columns([2, 3], gap="large")
    with left:
        st.header(METRIC_LABELS[metric])
        st.caption("Mỗi điểm là một lần chạy, vạch đen là trung vị. Trục dọc không bắt đầu từ 0.")
        run_points(result["valid"], metric, [name])
    with right:
        st.header("Thời gian từng bước")
        st.caption("Trung vị của 20 lần chạy.")
        stages = with_labels(tables["stages"])
        limit = stages[stages["mode"] == mode]["median_seconds"].max() * 1.14
        grouped_bars(stages[stages["Cấu hình"] == name], "step", "median_seconds", analyze.STEPS, "Giây",
                     f"Thời gian trung vị từng bước, {name.lower()}", limit=limit)
        download(tables["stages"], "stages")

    st.header("Kiểm định khác biệt")
    test = tables["platform_tests"].query("metric == @metric and cache == @cache and mode == @mode").iloc[0]
    verdict = "có khác biệt có ý nghĩa thống kê" if test["significant"] else "chưa thấy khác biệt có ý nghĩa thống kê"
    st.write(f"Kruskal-Wallis: {verdict} giữa ba nền tảng (H = {analyze.vietnamese_number(test['h_statistic'], 1)}, "
             f"p sau hiệu chỉnh Holm {'' if test['p_holm'] < 0.001 else '= '}{p_value_text(test['p_holm'])}, "
             f"epsilon bình phương = {analyze.vietnamese_number(test['epsilon_squared'], 2)}).")
    pairs = tables["platform_pairs"].query("metric == @metric and cache == @cache and mode == @mode")
    labels = [f"{analyze.PLATFORM_LABELS[first]} → {analyze.PLATFORM_LABELS[second]}" for first, second in zip(pairs["first"], pairs["second"])]
    show_table(comparison_view(pairs, {"Từ → sang": labels}))
    st.caption("Mann-Whitney U hai phía, hiệu chỉnh Holm trên 12 cặp. Số giây giảm dương nghĩa là nền tảng đứng sau nhanh hơn. "
               "Cliff's delta là cỡ hiệu ứng, từ -1 tới 1.")
    if metric == analyze.TOTAL and not cache and mode == "sequential":
        st.caption(f"Nếu chỉ tính các lần chạy giãn nhịp, GitHub Actions và GitLab CI chỉ còn chênh {slow_pace_text(tables, 'platform')}, "
                   "nhỏ hơn độ lệch lớn nhất đo được giữa ba máy ảo (4,1%).")
    download(tables["platform_pairs"], "platform_pairs")

    st.header("Thời gian chờ và chuẩn bị")
    st.caption("Cộng cả pipeline, trung vị. Thiếu cột nghĩa là cấu hình không dùng cache, hoặc nền tảng không có hay không tách được phần đó.")
    overhead = with_labels(tables["overhead"])
    overhead["component"] = overhead["component"].map(COMPONENT_LABELS)
    grouped_bars(overhead[overhead["Cấu hình"] == name], "component", "median_seconds", COMPONENT_LABELS.values(), "Giây",
                 f"Thời gian chờ và chuẩn bị, {name.lower()}")
    download(tables["overhead"], "overhead")


def slow_pace_text(tables, question):
    rows = tables["sensitivity"].query("check == 'slow_pace_only' and question == @question")
    row = (rows[rows["platform"] == "gitlab"] if question == "parallel" else rows).iloc[0]
    return (f"{analyze.vietnamese_number(row['difference_seconds_check'], 1)} giây "
            f"({analyze.vietnamese_number(row['difference_percent_check'], 1)}%)")


def parallel_summary(effect):
    helped = effect[effect["significant"]]["difference_percent"]
    unchanged = [f"{analyze.PLATFORM_LABELS[platform]} {analyze.CACHE_LABELS[cache].lower()}"
                 for platform, cache in effect[~effect["significant"]][["platform", "cache"]].itertuples(index=False)]
    text = (f"Khi chạy cùng lúc trên 2 vCPU, `unit-test` và `static-analysis` đều kéo dài hơn, nên tổng thời gian chỉ giảm "
            f"{analyze.vietnamese_number(helped.min(), 1)}% tới {analyze.vietnamese_number(helped.max(), 1)}%")
    return text + (f". Không thấy khác biệt ở {', '.join(unchanged)}." if unchanged else ".")


def timeline_chart(tables, cache):
    timeline = with_labels(tables["timeline"].query("cache == @cache"))
    timeline["group"] = timeline["step"].where(timeline["step"].isin(STEP_GROUPS), STEP_GROUPS[2])
    lanes = ["Tuần tự", "Song song", "Song song, static-analysis"]
    timeline["lane"] = [lanes[2] if mode == "parallel" and step == "static-analysis" else analyze.MODE_LABELS[mode]
                        for mode, step in zip(timeline["mode"], timeline["step"])]
    timeline = with_text(timeline, "duration_seconds", 0)
    for column in ("duration", "start_offset", "finish_offset"):
        timeline = with_text(timeline, f"{column}_seconds", 1, f"{column}_text")
    limit = timeline["finish_offset_seconds"].max() * 1.02
    for order, platform in enumerate(PLATFORM_NAMES):
        data = timeline[timeline["Nền tảng"] == platform]
        last = order == len(PLATFORM_NAMES) - 1
        legend = alt.Legend(title=None) if order == 0 else None
        bar = alt.Chart(data).encode(
            x=alt.X("start_offset_seconds:Q", title="Giây từ lúc tạo pipeline" if last else None,
                    scale=alt.Scale(domain=[0, limit], nice=False), axis=alt.Axis(tickCount=7)),
            x2="finish_offset_seconds:Q",
            y=alt.Y("lane:N", sort=lanes, title=None, axis=alt.Axis(minExtent=170)),
            tooltip=[alt.Tooltip("step:N", title="Bước"),
                     alt.Tooltip("duration_text:N", title="Thời lượng (giây)"),
                     alt.Tooltip("start_offset_text:N", title="Bắt đầu (giây)"),
                     alt.Tooltip("finish_offset_text:N", title="Kết thúc (giây)")]
        ).mark_bar(size=24, stroke="white", strokeWidth=2).encode(
            color=alt.Color("group:N", scale=alt.Scale(domain=STEP_GROUPS, range=STEP_COLORS), legend=legend))
        middle = data.assign(middle=(data["start_offset_seconds"] + data["finish_offset_seconds"]) / 2)
        text = alt.Chart(middle[middle["group"] != STEP_GROUPS[2]]).mark_text(fontSize=12).encode(
            x="middle:Q", y=alt.Y("lane:N", sort=lanes), text=alt.Text("label:N"),
            color=alt.condition(alt.datum.step == "unit-test", alt.value("white"), alt.value(analyze.INK)))
        st.subheader(platform)
        draw(bar + text, 165 if order == 0 else 155 if last else 135, f"Trình tự các bước trên {platform}")


def effect_page():
    st.title("Cache và song song")
    metric = analyze.TOTAL
    tables = load_result()["tables"]

    st.header("Cache giảm được bao nhiêu")
    mode = st.segmented_control("Kiểu chạy", analyze.MODES, default="sequential", required=True, format_func=analyze.MODE_LABELS.get, key="effect_mode")
    stages = with_labels(tables["stages"]).query("mode == @mode").pivot(
        index=["step", "Nền tảng"], columns="cache", values="median_seconds").reset_index()
    stages["saved"] = stages[False] - stages[True]
    grouped_bars(stages[["step", "Nền tảng", "saved"]], "step", "saved", analyze.STEPS, "Số giây giảm được",
                 "Số giây giảm được nhờ cache ở từng bước")
    effect = tables["cache_effect"].query("metric == @metric")
    show_table(comparison_view(effect, {"Nền tảng": effect["platform"].map(analyze.PLATFORM_LABELS),
                                        "Kiểu chạy": effect["mode"].map(analyze.MODE_LABELS)}))
    st.caption("So tổng thời gian không cache (trước) và có cache (sau). Mann-Whitney U hai phía, hiệu chỉnh Holm trên 6 cặp.")
    download(tables["cache_effect"], "cache_effect")

    st.header("Chạy song song giảm được bao nhiêu")
    effect = tables["parallel_effect"].query("metric == @metric")
    st.write(parallel_summary(effect))
    cache = st.segmented_control("Cache", [False, True], default=True, required=True, format_func=analyze.CACHE_LABELS.get, key="effect_cache")
    timeline_chart(tables, cache)
    download(tables["timeline"], "timeline")
    show_table(comparison_view(effect, {"Nền tảng": effect["platform"].map(analyze.PLATFORM_LABELS),
                                        "Cache": effect["cache"].map(analyze.CACHE_LABELS)}))
    st.caption("So tổng thời gian tuần tự (trước) và song song (sau). Mann-Whitney U hai phía, hiệu chỉnh Holm trên 6 cặp. "
               "Ở Jenkins không cache, hai kiểu chạy được đo ở hai nhịp khác nhau nên chưa thể khẳng định chênh lệch là do chạy song song. "
               f"Ở GitLab CI không cache, nếu chỉ tính các lần chạy giãn nhịp thì mức giảm là {slow_pace_text(tables, 'parallel')}.")
    download(tables["parallel_effect"], "parallel_effect")

    st.header("Kết luận có vững không")
    sensitivity = tables["sensitivity"]
    checks = {"without_cache_miss": "Bỏ các lần có cache nhưng vẫn phải tải vài tệp",
              "without_cleaning_time": "Trừ thời gian xóa cache của biến thể không cache",
              "without_missed_overlap": "Bỏ các lần song song mà hai bước không thực sự chạy cùng lúc",
              "fast_pace_only": "Tuần tự không cache: chỉ giữ các lần chạy sát nhau",
              "slow_pace_only": "Tuần tự không cache: chỉ giữ các lần chạy giãn nhịp"}
    show_table(sensitivity.groupby("check", sort=False).agg(total=("same_conclusion", "size"), same=("same_conclusion", "sum"))
               .astype(int).reset_index().assign(check=lambda table: table["check"].map(checks))
               .rename(columns={"check": "Cách tính lại", "total": "Số so sánh bị ảnh hưởng", "same": "Giữ nguyên kết luận"}))
    st.caption("Giữ nguyên kết luận nghĩa là cùng chiều và cùng có hoặc cùng không có ý nghĩa thống kê; độ lớn vẫn có thể thay đổi.")
    download(sensitivity, "sensitivity")


def idle_text(idle):
    minutes = [f"{analyze.vietnamese_number(count * 2 / 60)} phút ở {name}" for name, count in zip(idle["Nền tảng"], idle["n"])]
    return ", ".join(minutes)


def resource_page():
    st.title("Tài nguyên")
    resources = load_result()["tables"]["resources"]
    cache, mode, other = config_filters("resource")
    group = other.selectbox("Thành phần", list(RESOURCE_GROUPS), key="resource_group")
    usage = with_labels(resources.assign(cache=lambda table: table["cache"].eq(True)).fillna({"mode": "sequential"}))
    running = usage[(usage["state"] == "running") & (usage["Cấu hình"] == config_name(cache, mode))]
    idle = usage[usage["state"] == "idle"]
    states = ["Khi rảnh, trung bình", "Khi chạy, trung bình", "Khi chạy, đỉnh"]
    cpu, memory = RESOURCE_GROUPS[group]
    for measure, title, digits in ((cpu, "CPU (% của cả máy)", 1), (memory, "RAM (MB)", 0)):
        parts = [(states[0], idle, f"{measure}_mean"), (states[1], running, f"{measure}_mean"), (states[2], running, f"{measure}_peak")]
        data = pd.concat([pd.DataFrame({"state": state, "Nền tảng": rows["Nền tảng"], "value": rows[name]})
                          for state, rows, name in parts], ignore_index=True)
        st.header(title)
        grouped_bars(data, "state", "value", states, title, f"{title} của {group.lower()}", digits=digits)
    st.caption("Mỗi lần chạy cho một giá trị trung bình và một giá trị đỉnh; biểu đồ vẽ trung vị của 20 lần. "
               f"Khi rảnh là các mẫu cách mọi lần chạy ít nhất 60 giây, lấy trong khoảng {idle_text(idle)}. "
               "Ứng dụng staging chỉ được tính lúc container của nó đang chạy.")

    st.header("Số phút máy cho mỗi lần chạy")
    st.caption("Tổng thời gian các bước, tức số phút runner bị chiếm.")
    all_running = usage[usage["state"] == "running"]
    grouped_bars(all_running, "Cấu hình", "machine_minutes", CONFIG_NAMES, "Phút", "Số phút máy theo cấu hình")
    show_table(pd.DataFrame({
        "Cấu hình": all_running["Cấu hình"],
        "Nền tảng": all_running["Nền tảng"],
        "Phút máy": all_running["machine_minutes"],
        "CPU trung bình (%)": all_running["host_cpu_percent_mean"],
        "RAM trung bình (MB)": all_running["host_memory_used_mb_mean"],
        "RAM đỉnh (MB)": all_running["host_memory_used_mb_peak"],
    }))
    download(resources, "resources")


def main():
    st.set_page_config(page_title="Kết quả benchmark CI/CD", layout="wide")
    st.navigation([
        st.Page(overview_page, title="Tổng quan", url_path="overview", default=True),
        st.Page(platform_page, title="So sánh nền tảng", url_path="platforms"),
        st.Page(effect_page, title="Cache và song song", url_path="effects"),
        st.Page(resource_page, title="Tài nguyên", url_path="resources"),
    ]).run()


if __name__ == "__main__":
    main()
