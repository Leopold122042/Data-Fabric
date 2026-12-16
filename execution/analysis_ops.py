"""Bounded table transformations for the analysis worker."""

import hashlib
import base64
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from platform_core.storage import DomainError

# Name, minimum and maximum input columns, interpretation, output columns.
OPS = {
    "compare": (
        "分支对照报告",
        0,
        0,
        "对照两个分支同名列的完整性和基数",
        "字段 左记录数 右记录数 左缺失 右缺失 左唯一值 右唯一值",
    ),
    "remove_columns": ("移除字段", 1, 80, "仅移除明确列出的字段，保留其他列", ""),
    "date_iso": ("统一日期", 1, 12, "仅转换有效的完整年月日，保留时间戳与不完整日期", ""),
    "group_median": ("组内中位数填补", 2, 4, "先选分组列，末列为需填补的数值，组内无值则保留缺失", "+填补"),
    "latest": ("每组保留最新记录", 2, 4, "先选分组标识，末列为时间，同一时间保留并列记录", ""),
    "drop_missing": ("移除缺失行", 1, 12, "任一选中列为空则移除该行", ""),
    "chart": ("柱状图", 2, 2, "类别列、数值列，保留所有行，图示前30行", ""),
    "report": ("数据概况报告", 0, 0, "逐列汇总，返回可继续加工的报告表", "字段 记录数 缺失数 唯一值数 均值"),
    "quality": ("质量检查", 0, 0, "全部字段", "字段 缺失数 唯一值数 完整率"),
    "dedup": ("整行去重", 0, 0, "比较全部字段", ""),
    "trim": ("清除首尾空格", 1, 12, "文本列", ""),
    "median": ("中位数填补", 1, 12, "数值列，附填补标记", "+列名_填补"),
    "outlier": ("异常标记", 1, 1, "数值，四分位距 1.5 倍", "+异常"),
    "fusion": ("合并互补字段", 2, 2, "同一行优先列、备用列，主列为空时补齐", "+融合值 冲突"),
    "ratio": ("比率特征", 2, 2, "分子、分母，零分母留空", "+比率"),
    "scale": ("标准化", 1, 1, "非恒定数值列，样本标准差", "+标准分"),
    "describe": ("描述统计", 1, 12, "数值列", "字段 有效数 均值 中位数 标准差 下四分位 上四分位"),
    "group": ("分组统计", 2, 5, "分组列，最后一列是数值", "分组列及 记录数 有效数 均值 合计"),
    "count": ("分组计数", 1, 4, "所有分组列", "分组列及 记录数"),
    "correlation": ("秩相关检验", 2, 2, "两列数值，Spearman 双侧", "相关系数 P值 有效数"),
    "welch": (
        "两组均值检验",
        2,
        2,
        "两组分类、数值，Welch 双侧",
        "第一组 第二组 均值差 P值 置信下限 置信上限",
    ),
    "monthly": ("按月汇总", 2, 2, "时间、数值，UTC 月份", "月份 有效数 均值 合计"),
    "rolling": ("移动平均", 2, 2, "时间、数值，最近三条完整记录", "+移动均值"),
    "trend": (
        "趋势预测",
        2,
        2,
        "时间、数值，按实际间隔拟合线性趋势并外推一个中位间隔",
        "每日斜率 下一期 下一期预测",
    ),
    "cluster": ("自动分群", 2, 10, "数值特征，标准化后比较 2 至 5 群", "+分群 轮廓系数"),
    "pca": ("主成分降维", 2, 10, "数值特征，标准化降至二维", "+主成分1 主成分2"),
    "predict": (
        "回归模型比较",
        2,
        10,
        "数值特征、末列目标，按输入顺序前80%训练，后20%验证",
        "模型 训练数 验证数 MAE RMSE",
    ),
    "classify": (
        "分类模型比较",
        2,
        10,
        "数值特征、末列二分类标签，固定随机分层留出20%",
        "模型 训练数 验证数 准确率 宏F1",
    ),
    "network": ("关系网络分析", 2, 2, "起点、终点，无向去重边", "节点 邻居数 连通分量 中心性"),
    "contribution": ("变化贡献分解", 3, 3, "分组、两期、数值，按期值升序，缺组按零", "分组 前期 后期 变化量"),
    "keywords": ("文本关键词", 1, 1, "文本，按出现文档数统计", "关键词 文档数"),
    "image": ("影像特征", 1, 1, "内嵌 PNG/JPEG base64，单张至多100万像素", "+宽 高 平均亮度"),
    "did": (
        "双重差分",
        3,
        3,
        "处理组标记0/1、干预后标记0/1、数值，四组均值，需平行趋势假设",
        "对照前 对照后 处理前 处理后 双重差分",
    ),
    "optimize": ("预算优化", 2, 2, "每项成本、收益，每行最多选一次，需填写预算", "+入选"),
    "lag": ("滞后特征", 2, 3, "时间、数值、可选对象标识，每个对象按时间取上一条", "+上期值 变化量"),
    "cohort": (
        "观察队列",
        2,
        2,
        "对象标识、时间，按对象汇总观察期",
        "对象 首次时间 末次时间 观察天数 记录数",
    ),
    "retention": (
        "月度留存",
        2,
        2,
        "对象标识、时间，以首次出现月为起点",
        "起始月 间隔月 活跃对象 初始对象 留存率",
    ),
    "distance": ("地理距离", 4, 4, "起点纬度、起点经度、终点纬度、终点经度，球面距离", "+距离公里"),
    "drift": ("分布变化", 2, 2, "两期、数值，双样本 KS 检验", "第一期 第二期 KS统计量 P值"),
    "anova": ("多组差异检验", 2, 2, "分组、数值，单因素方差分析，假设独立同方差", "组数 F值 P值"),
    "sensitivity": (
        "异常值敏感性",
        1,
        1,
        "数值，比较原均值与剔除四分位距异常后的均值",
        "原均值 处理后均值 排除数",
    ),
    "text_group": ("文本聚类", 1, 1, "按字符片段 TF-IDF 聚为三组", "+文本群组"),
    "importance": (
        "特征贡献",
        2,
        10,
        "数值特征、末列连续目标，随机森林留出集置换重要性，非因果解释",
        "特征 平均误差增量 标准差",
    ),
    "split": ("按对象划分数据集", 1, 1, "对象标识，按唯一对象约8:2固定划分", "+子集"),
}


def require(condition, message):
    if not condition:
        raise DomainError(message)


def compute(frame, step):
    import numpy as np
    import pandas as pd
    from scipy import stats

    op, cols = step["op"], step["fields"]
    require(set(cols) <= set(frame), "上一步结果中缺少所选字段")
    data = frame.copy()

    def add(**values):
        require(not set(values).intersection(data), "新增列与已有字段重名，请调整步骤")
        return data.assign(**values)

    def numbers(keys):
        raw = data[keys]
        values = raw.apply(pd.to_numeric, errors="coerce").astype(float)
        require(
            not (values.isna() & raw.notna()).any().any() and not np.isinf(values).any().any(),
            "请使用数值列，先处理无效数值",
        )
        return values

    def complete(keys):
        values = numbers(keys)
        require(not values.isna().any().any(), "存在缺失值，请先填补或调整字段")
        return values

    def report(rows):
        return pd.DataFrame(rows, columns=OPS[op][4].split())

    if op == "remove_columns":
        require(len(cols) < len(data.columns), "不可移除全部字段")
        return data.drop(columns=cols)
    if op in ("drop_missing", "group_median", "median", "latest"):
        for c in cols:
            if data[c].dtype.kind in ("O", "U", "S"):
                data[c] = data[c].map(lambda v: None if isinstance(v, str) and not v.strip() else v)
    if op == "date_iso":
        import datetime, re

        def iso(v):
            if isinstance(v, str) and re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", v):
                try:
                    return datetime.datetime.strptime(v.replace("/", "-"), "%Y-%m-%d").date().isoformat()
                except ValueError:
                    pass
            return v

        for c in cols:
            data[c] = data[c].map(iso)
        return data
    if op in ("latest", "group_median"):
        keys, field = cols[:-1], cols[-1]
        require(not data[keys].isna().any().any(), "分组字段存在缺失，请先处理")
        if op == "latest":
            require(not pd.api.types.is_numeric_dtype(data[field]), "请选择日期时间列")
            times = pd.to_datetime(data[field], errors="coerce", utc=True, format="ISO8601")
            require(times.notna().all(), "时间包含缺失或非标准日期，请先统一格式")
            return data[times == times.groupby([data[k] for k in keys]).transform("max")]
        vals = numbers([field])[field]
        filled = vals.fillna(vals.groupby([data[k] for k in keys]).transform("median"))
        data[field] = filled
        return add(**{field + "_填补": vals.isna() & filled.notna()})
    if op == "drop_missing":
        return data.dropna(subset=cols)
    if op == "chart":
        complete([cols[1]])
        return data
    if op == "report":
        rows = []
        for key in data:
            values = data[key].dropna()
            numeric = pd.to_numeric(values, errors="coerce")
            rows.append(
                [
                    key,
                    len(data),
                    int(data[key].isna().sum()),
                    data[key].nunique(),
                    numeric.mean() if len(values) and numeric.notna().all() else None,
                ]
            )
        return report(rows)
    if op == "quality":
        return report(
            [[c, int(data[c].isna().sum()), data[c].nunique(), data[c].notna().mean()] for c in data]
        )
    if op == "dedup":
        return data.drop_duplicates()
    if op == "trim":
        for c in cols:
            data[c] = data[c].map(lambda v: v.strip() if isinstance(v, str) else v)
        return data
    x = cols[0]
    if op in ("cohort", "retention", "lag"):
        time_col = cols[0] if op == "lag" else cols[1]
        dates = pd.to_datetime(data[time_col].astype(str), utc=True, errors="coerce", format="mixed")
        require(dates.notna().all(), "时间字段有缺失或无法识别的日期")
        if op == "lag":
            order = dates.sort_values(kind="stable").index
            v = numbers([cols[1]])[cols[1]].loc[order]
            if len(cols) == 3:
                require(data[cols[2]].notna().all(), "对象编号缺失，无法计算滞后值")
                previous = v.groupby(data[cols[2]]).shift()
            else:
                previous = v.shift()
            return add(上期值=previous, 变化量=v - previous).loc[order]
        require(data[x].notna().all(), "对象编号缺失，无法构建队列")
        groups = dates.groupby(data[x], sort=False)
        if op == "cohort":
            return report(
                [
                    [k, g.min().isoformat(), g.max().isoformat(), (g.max() - g.min()).days, len(g)]
                    for k, g in groups
                    if len(g) >= 5
                ]
            )
        months = dates.dt.year * 12 + dates.dt.month - 1
        start = months.groupby(data[x]).transform("min")
        counts = data[x].groupby([start, months - start]).nunique()
        return report(
            [
                [f"{m//12}-{m%12+1:02d}", offset, n, counts[m, 0], n / counts[m, 0]]
                for (m, offset), n in counts.items()
                if n >= 5
            ]
        )
    if op == "distance":
        a, b, c, d = complete(cols).to_numpy().T
        require(
            max(abs(a).max(), abs(c).max()) <= 90 and max(abs(b).max(), abs(d).max()) <= 180,
            "经纬度超出有效范围",
        )
        a, b, c, d = np.radians([a, b, c, d])
        hav = np.sin((c - a) / 2) ** 2 + np.cos(a) * np.cos(c) * np.sin((d - b) / 2) ** 2
        return add(距离公里=12742 * np.arcsin(np.sqrt(np.clip(hav, 0, 1))))
    if op in ("anova", "drift"):
        groups = [(key, g.dropna()) for key, g in numbers([cols[1]])[cols[1]].groupby(data[x])]
        require(len(groups) >= 2 and min(len(g) for _, g in groups) >= 5, "每个分组至少需要五条有效记录")
        if op == "drift":
            require(len(groups) == 2, "请选择恰好两个时期")
            (a, u), (b, v) = groups
            test = stats.ks_2samp(u, v)
            return report([[a, b, test.statistic, test.pvalue]])
        test = stats.f_oneway(*(g for _, g in groups))
        require(np.isfinite(test.statistic), "组内变异不足")
        return report([[len(groups), test.statistic, test.pvalue]])
    if op == "sensitivity":
        v = numbers(cols)[x].dropna()
        require(len(v) >= 4, "敏感性分析至少需要四条有效记录")
        a, b = v.quantile([0.25, 0.75])
        retained = v[v.between(a - 1.5 * (b - a), b + 1.5 * (b - a))]
        return report([[v.mean(), retained.mean(), len(v) - len(retained)]])
    if op == "text_group":
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.cluster import KMeans

        require(
            data[x].nunique() >= 3
            and data[x].notna().all()
            and data[x].astype(str).str.len().sum() <= 200000,
            "需要至少三种文本、无空值且总长不超过20万字",
        )
        vectors = TfidfVectorizer(analyzer="char", ngram_range=(1, 3), max_features=4000).fit_transform(
            data[x].astype(str)
        )
        return add(文本群组=KMeans(n_clusters=3, n_init=5, random_state=42).fit_predict(vectors) + 1)
    if op == "median":
        for c in cols:
            values = numbers([c])[c]
            require(values.notna().any(), "整列缺失，无法计算中位数")
            data = add(**{c + "_填补": values.isna()})
            data[c] = values.fillna(values.median())
        return data
    if op == "fusion":
        a, b = data[x], data[cols[1]]
        return add(
            融合值=a.astype(object).combine_first(b.astype(object)), 冲突=a.notna() & b.notna() & a.ne(b)
        )
    if op == "split":
        ids = data[x].drop_duplicates()
        require(len(ids) >= 2 and not ids.isna().any(), "至少需要两个有效对象，标识不能缺失")
        test = ids.sample(n=max(1, round(len(ids) * 0.2)), random_state=42)
        return add(子集=np.where(data[x].isin(test), "验证", "训练"))
    if op == "keywords":
        from collections import Counter
        from execution.research_types import terms

        require(data[x].astype(str).str.len().sum() <= 200000, "关键词提取最多处理20万字")
        counts = Counter()
        for value in data[x].dropna():
            counts.update(set(terms(str(value))))
        return report([(term, n) for term, n in counts.most_common(100) if n >= 5])
    if op == "image":
        from PIL import Image, ImageStat

        require(len(data) <= 50, "影像分析单次最多50张")
        features = []
        for value in data[x]:
            try:
                raw = base64.b64decode(str(value).split(",")[-1], validate=True)
                with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG"]) as image:
                    require(image.width * image.height <= 1000000, "影像分辨率超过限制")
                    features.append((*image.size, ImageStat.Stat(image.convert("L")).mean[0]))
            except (ValueError, OSError, Image.DecompressionBombError):
                raise DomainError("需要内嵌 PNG 或 JPEG 数据，文件路径和索引不能代替图像") from None
        return add(**dict(zip(["宽", "高", "平均亮度"], zip(*features))))
    if op == "network":
        import networkx as nx

        graph = nx.Graph()
        graph.add_edges_from(data[cols].dropna().itertuples(index=False, name=None))
        graph.remove_edges_from(list(nx.selfloop_edges(graph)))
        scores = nx.degree_centrality(graph)
        return report(
            [
                [v, graph.degree(v), i, scores[v]]
                for i, part in enumerate(nx.connected_components(graph), 1)
                for v in part
            ]
        )
    if op == "count":
        return data.groupby(cols, dropna=False, sort=False).size().reset_index(name="记录数")
    if op in ("group", "monthly", "rolling", "trend", "contribution", "welch"):
        target = cols[-1]
        values = numbers([target])[target]
        if op == "welch":
            groups = [(key, g.dropna()) for key, g in values.groupby(data[x], sort=False)]
            require(
                len(groups) == 2 and min(len(g) for _, g in groups) >= 5, "每组至少五个有效数值，且恰好两组"
            )
            (a, u), (b, v) = groups
            test = stats.ttest_ind(u, v, equal_var=False)
            require(np.isfinite(test.pvalue), "组内缺乏变异，无法检验")
            return report([[a, b, u.mean() - v.mean(), test.pvalue, *test.confidence_interval()]])
        if op == "group":
            groups = values.groupby([data[k] for k in cols[:-1]], dropna=False, sort=False)
            return groups.agg(
                记录数="size", 有效数="count", 均值="mean", 合计=lambda g: g.sum(min_count=1)
            ).reset_index()
        if op == "contribution":
            require(
                data[cols[1]].nunique() == 2 and not data[cols].isna().any().any(),
                "需要两个时期及完整分组和数值",
            )
            by_period = values.groupby([data[x], data[cols[1]]])
            pivot = by_period.sum().unstack()
            pivot = pivot.loc[by_period.count().unstack(fill_value=0).min(axis=1) >= 5]
            return report([[k, a, b, b - a] for k, (a, b) in pivot.iterrows()])
        dates = pd.to_datetime(data[x].astype(str), errors="coerce", utc=True, format="mixed")
        require(not dates.isna().any(), "需要可解析的日期或时间")
        if op == "monthly":
            return (
                values.groupby(dates.dt.strftime("%Y-%m").rename("月份"))
                .agg(有效数="count", 均值="mean", 合计=lambda g: g.sum(min_count=1))
                .reset_index()
            )
        order = dates.sort_values(kind="stable").index
        if op == "rolling":
            return add(移动均值=values.loc[order].rolling(3).mean()).loc[order]
        days = (dates.loc[order] - dates.min()).dt.total_seconds() / 86400
        require(
            len(days) >= 4 and days.is_unique and values.notna().all(), "趋势需要至少四个不同时间点及完整数值"
        )
        fit = stats.linregress(days, values.loc[order])
        gap = days.diff().median()
        return report(
            [
                [
                    fit.slope,
                    (dates.max() + pd.Timedelta(days=gap)).isoformat(),
                    fit.intercept + fit.slope * (days.max() + gap),
                ]
            ]
        )
    if op == "describe":
        return report(
            [
                [c, v.count(), v.mean(), v.median(), v.std(), v.quantile(0.25), v.quantile(0.75)]
                for c, v in numbers(cols).items()
            ]
        )
    if op == "outlier":
        v = numbers(cols)[x]
        a, b = v.quantile([0.25, 0.75])
        return add(异常=(~v.between(a - 1.5 * (b - a), b + 1.5 * (b - a))).astype("boolean").where(v.notna()))
    if op == "ratio":
        a, b = numbers(cols).to_numpy().T
        return add(比率=np.divide(a, b, out=np.full_like(a, np.nan), where=b != 0))
    if op == "scale":
        v = numbers(cols)[x]
        require(v.std() > 0, "标准化需要至少两个不同数值")
        return add(标准分=(v - v.mean()) / v.std())
    if op == "correlation":
        pairs = numbers(cols).dropna()
        require(len(pairs) >= 3 and pairs.nunique().min() > 1, "秩相关需要至少三对有效值且两列都有变化")
        return report([[*stats.spearmanr(*pairs.to_numpy().T), len(pairs)]])
    if op == "did":
        a, b, y = complete(cols).to_numpy().T
        require(set(a) == set(b) == {0, 1}, "处理组与干预后标记均须为0和1")
        cells = [y[(a == i) & (b == j)] for i in (0, 1) for j in (0, 1)]
        require(min(map(len, cells)) >= 5, "双重差分四组各需至少五条记录")
        u, v, w, z = [g.mean() for g in cells]
        return report([[u, v, w, z, (z - w) - (v - u)]])
    if op == "optimize":
        from scipy.optimize import milp, Bounds, LinearConstraint

        costs, gains = complete(cols).to_numpy().T
        require(len(costs) <= 1000 and min(costs) >= 0, "成本须非负，最多1000个候选项")
        solution = milp(
            -gains,
            integrality=1,
            bounds=Bounds(0, 1),
            constraints=LinearConstraint(costs, 0, step["budget"]),
            options={"time_limit": 3},
        )
        require(solution.success, "限定时间内未求得最优解")
        return add(入选=solution.x > 0.5)
    return model(op, complete(cols if op in ("cluster", "pca") else cols[:-1]), data[cols[-1]], add, report)


def model(op, features, target, add, report):
    import numpy as np
    from sklearn import metrics
    from sklearn.preprocessing import StandardScaler
    from sklearn.model_selection import train_test_split
    from sklearn.linear_model import LinearRegression, LogisticRegression
    from sklearn.ensemble import RandomForestRegressor, RandomForestClassifier

    require(len(features) >= 5 and features.nunique().max() > 1, "请提供至少五行有变化的特征")
    if op in ("cluster", "pca"):
        values = StandardScaler().fit_transform(features)
        if op == "pca":
            from sklearn.decomposition import PCA

            a, b = PCA(n_components=2).fit_transform(values).T
            return add(主成分1=a, 主成分2=b)
        from sklearn.cluster import KMeans

        options = []
        for k in range(2, min(5, len(features.drop_duplicates()), len(values) - 1) + 1):
            labels = KMeans(n_clusters=k, n_init=5, random_state=42).fit_predict(values)
            if 1 < len(set(labels)) < len(values):
                score = metrics.silhouette_score(
                    values, labels, sample_size=min(1000, len(values)), random_state=42
                )
                options.append((score, labels))
        require(options, "无法形成可区分的群体")
        score, labels = max(options, key=lambda item: item[0])
        return add(分群=labels + 1, 轮廓系数=score)
    require(len(features) >= 20 and target.notna().all(), "模型比较需要至少20行和完整标签")
    classification = op == "classify"
    if classification:
        require(target.nunique() == 2 and target.value_counts().min() >= 5, "二分类需要两类，每类至少五条")
        models = [
            ("逻辑回归", LogisticRegression(max_iter=500)),
            ("随机森林", RandomForestClassifier(n_estimators=40, random_state=42)),
        ]
    else:
        target = target.astype(float)
        require(np.isfinite(target).all(), "回归目标须为有限数值")
        models = [
            ("线性回归", LinearRegression()),
            ("随机森林", RandomForestRegressor(n_estimators=40, random_state=42)),
        ]
    train, test, y, z = train_test_split(
        features,
        target,
        test_size=0.2,
        shuffle=classification,
        stratify=target if classification else None,
        random_state=42 if classification else None,
    )
    require(y.nunique() > 1, "训练集目标没有变化")
    if op == "importance":
        from sklearn.inspection import permutation_importance

        fitted = models[1][1].fit(train, y)
        scores = permutation_importance(
            fitted, test, z, scoring="neg_mean_absolute_error", random_state=42, n_repeats=5
        )
        return report(list(zip(features.columns, scores.importances_mean, scores.importances_std)))
    scaler = StandardScaler().fit(train)
    rows = []
    for name, estimator in models:
        pred = estimator.fit(scaler.transform(train), y).predict(scaler.transform(test))
        scores = (
            (metrics.accuracy_score(z, pred), metrics.f1_score(z, pred, average="macro", zero_division=0))
            if classification
            else (metrics.mean_absolute_error(z, pred), metrics.mean_squared_error(z, pred) ** 0.5)
        )
        rows.append([name, len(train), len(test), *scores])
    return report(rows)


def execute(result, steps, export=False, page=None, expected=None):
    import pandas as pd

    frames = [pd.DataFrame(result["rows"], columns=result["columns"])]
    records = []

    def evaluate(step):
        start = time.monotonic()
        source = frames[step["input"]]
        try:
            if step["op"] == "compare":
                other = frames[step.get("right", 0)]

                def profile(df, k):
                    return [int(df[k].isna().sum()), df[k].nunique()] if k in df else [None, None]

                rows = []
                for k in dict.fromkeys([*source, *other]):
                    a, b = profile(source, k), profile(other, k)
                    rows.append([k, len(source), len(other), a[0], b[0], a[1], b[1]])
                table = pd.DataFrame(rows, columns=OPS["compare"][4].split())
            else:
                table = compute(source, step).reset_index(drop=True)
                if step["op"] in ("count", "group", "monthly"):
                    support = "记录数" if step["op"] == "count" else "有效数"
                    table = table.loc[table[support] >= 5].reset_index(drop=True)
            require(table.columns.is_unique and len(table.columns) <= 100, "输出列重名或超过100列")
            require(len(table) <= 20000, "中间结果超过两万行")
            content = table.to_json(
                orient="split", index=False, force_ascii=False, double_precision=15
            ).encode()
            require(len(content) <= 16000000, "中间结果超过 16 MB，请缩小输入范围")
            return table, {
                "hash": hashlib.sha256(content).hexdigest(),
                "rows": len(table),
                "ms": round((time.monotonic() - start) * 1000, 1),
            }
        except DomainError:
            raise
        except (ValueError, TypeError, ArithmeticError, KeyError, IndexError):
            raise DomainError("字段类型、列名或数据范围不适用，请调整选择") from None

    with ThreadPoolExecutor(max_workers=2) as pool:
        while len(frames) <= len(steps):
            batch = []
            for step in steps[len(frames) - 1 :]:
                if max(step["input"], step.get("right", 0)) >= len(frames):
                    break
                batch.append(pool.submit(evaluate, step))
            require(batch, "任务存在循环依赖")
            for future in batch:
                try:
                    table, record = future.result()
                except DomainError as exc:
                    raise DomainError(f"第 {len(frames)} 步失败：{exc}") from None
                if expected and len(records) < len(expected):
                    require(record["hash"] == expected[len(records)], "重算结果已变化，已停止使用旧版本")
                frames.append(table)
                records.append(record)
    def table_units(index):
        return {key:v for key,v in result.get('units',{}).items() if key in frames[index].columns}
    if page is not None:
        table = frames[-1]
        sample = table.iloc[page * 50 : page * 50 + 50]
        return dict(
            columns=list(table.columns),
            **({"units":table_units(-1)} if table_units(-1) else {}),
            rows=len(table),
            missing=int(table.isna().sum().sum()),
            gaps=[
                int(table[c].isna().sum()) + sum(isinstance(x, str) and not x.strip() for x in table[c])
                for c in table.columns
            ],
            duplicates=int(table.duplicated().sum()),
            numeric=list(table.select_dtypes(include="number").columns[:3]),
            preview=json.loads(sample.to_json(orient="values", force_ascii=False, double_precision=15)),
        )
    if export == "table":
        table = frames[-1]
        return {
            "columns": list(table.columns),
            **({"units":table_units(-1)} if table_units(-1) else {}),
            "rows": json.loads(table.to_json(orient="values", force_ascii=False, double_precision=15)),
        }
    if export:
        from execution.result_workbook import _write_cell
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell

        require(sum(table.size for table in frames[1:]) <= 500000, "工作簿超过50万单元格，请减少步骤或数据量")
        book = Workbook(write_only=True)
        for index, table in enumerate(frames[1:], 1):
            if export == "last" and index != len(steps):
                continue
            sheet = book.create_sheet(f"{index} {OPS[steps[index-1]['op']][0]}")
            sheet.freeze_panes = "A2"
            units=table_units(index)
            for row in [
                [f"{c}（{units[c]['unit']}）" if c in units else c for c in table.columns],
                *json.loads(table.to_json(orient="values", force_ascii=False, double_precision=15)),
            ]:
                cells = []
                for value in row:
                    cell = WriteOnlyCell(sheet)
                    _write_cell(cell, value)
                    cells.append(cell)
                sheet.append(cells)
        stream = io.BytesIO()
        book.save(stream)
        return {"xlsx": base64.b64encode(stream.getvalue()).decode("ascii")}
    for index, record in enumerate(records, 1):
        table = frames[index]
        record["columns"] = list(table.columns)
        sample = table.head(30)
        sample = sample.map(lambda v: v[:240] + "…" if isinstance(v, str) and len(v) > 240 else v)
        record["preview"] = json.loads(
            sample.to_json(orient="values", force_ascii=False, double_precision=15)
        )
    return records
