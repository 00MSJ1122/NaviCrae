"""Evidence-backed review aggregation. Counts never come from model prose."""

import re
from collections import defaultdict

CATEGORIES = {
    "SIZE_FIT": {
        "label": "尺码与版型", "owner": "供应商 / 商品运营",
        "suggestion": "请供货商复测胸围、肩宽、衣长等关键尺寸，核对纸样、尺码表与批次公差；运营同步确认选码说明。",
        "verification": "双方确认关键部位尺寸、公差及抽检数量，复测改版样和下一批货，并跟踪同类评论。",
    },
    "MATERIAL": {
        "label": "面料与穿着体验", "owner": "供应商",
        "suggestion": "请供货商核对面料成分与克重，针对客户提及的手感、透气、掉毛或缩水问题做对应样布测试，再确认替代方案。",
        "verification": "按评论涉及的项目确认洗涤、起球、缩水或透气测试方法，留存前后对比样与检测记录。",
    },
    "WORKMANSHIP": {
        "label": "做工与耐用性", "owner": "供应商 / 质检",
        "suggestion": "请供货商检查缝线、接缝、拉链和辅料等被提及部位，核查工序与出厂抽检；提供改进样品及纠正措施。",
        "verification": "由质检按具体问题确认拉力、开合或缝制检查项，对改进样和下一批货复检。",
    },
    "COLOR_APPEARANCE": {
        "label": "颜色与外观", "owner": "供应商 / 商品运营",
        "suggestion": "请供货商核对色样、染色批次和外观一致性；运营对照实物检查商品图片与描述。",
        "verification": "在约定光源下对比实物和确认色样，记录色差或外观偏差并复核展示图片。",
    },
    "FUNCTION": {
        "label": "功能与使用", "owner": "供应商 / 产品",
        "suggestion": "按客户描述复现使用场景，请供货商验证相关功能、结构或配件，提供改进样与使用说明。",
        "verification": "把评论中的使用场景转为验收步骤，确认样品通过后再核查后续批次。",
    },
    "PACKAGING": {
        "label": "包装保护", "owner": "供应商 / 仓储物流",
        "suggestion": "核对内包装、缓冲、防潮与封口方式，区分出厂包装和仓库打包环节，试验改进后的保护方案。",
        "verification": "根据实际运输场景确认跌落、挤压或防潮验证方式，留存改进包装对比记录。",
    },
    "DELIVERY": {
        "label": "物流交付", "owner": "物流 / 履约",
        "suggestion": "由履约同事核对出库时间、承运轨迹与签收记录，确认延迟、丢件或错投发生环节，再与承运商沟通。",
        "verification": "核对相关订单和轨迹，跟踪后续送达时效及同类反馈。",
    },
    "SERVICE": {
        "label": "客服与售后", "owner": "客服",
        "suggestion": "由客服复核沟通与售后记录，核对响应时间和处理流程，补充必要说明并改进服务。",
        "verification": "复核对应工单的回复与解决情况，跟踪再次联系和同类投诉。",
    },
    "VALUE": {
        "label": "价格与性价比", "owner": "商品运营 / 采购",
        "suggestion": "对照客户预期、当前售价和实际用料做价值评估，与采购确认可改进配置或定价空间。",
        "verification": "确认成本、配置和商品承诺的一致性，跟踪改进后的价值反馈。",
    },
    "OTHER": {
        "label": "其他待核实", "owner": "客服 / 商品负责人",
        "suggestion": "先人工复核评论语义和关联商品，补充具体问题及使用场景后，再确定责任方与改进项目。",
        "verification": "补充可复现的问题描述、照片或关联记录，确认后再约定验收方法。",
    },
}

# A conservative fallback used only when the model is unavailable; visible as RULES_ONLY.
PATTERNS = {
    "SIZE_FIT": (
        r"尺码.{0,8}(偏小|偏大|略小|略大|不准|不合|太小|太大)|偏小|偏大|太紧|太松|不合身|"
        r"\b(too small|too large|too tight|too loose|runs? small|runs? large|sizing is off)\b",
        r"尺码.{0,5}(合适|准确)|合身|\b(fits? perfectly|true to size|great fit)\b",
    ),
    "MATERIAL": (
        r"起球|缩水|掉毛|闷热|扎皮肤|不透气|面料.{0,6}(差|硬|薄|粗糙)|"
        r"\b(pilling|shrunk|shrinks|itchy|not breathable|rough fabric|too thin)\b",
        r"柔软|透气|舒适|舒服|\b(soft|breathable|comfortable)\b",
    ),
    "WORKMANSHIP": (
        r"破损|开线|脱线|线头|缝线.{0,6}(破|差|松)|拉链.{0,5}(坏|卡)|断裂|做工.{0,4}差|"
        r"\b(torn|broken|fell apart|loose threads|seam.{0,10}(ripped|split)|zipper.{0,10}(stuck|broke))\b",
        r"做工.{0,4}(好|精细)|结实|耐用|\b(well made|durable|sturdy)\b",
    ),
    "COLOR_APPEARANCE": (
        r"色差|褪色|掉色|颜色.{0,6}(不符|不对|差)|与图片不符|"
        r"\b(faded|fading|wrong colou?r|colou?r.{0,12}(different|not as)|not as pictured)\b",
        r"颜色自然|颜色.{0,4}(好看|漂亮)|剪裁利落|\b(beautiful colou?r|looks great)\b",
    ),
    "FUNCTION": (
        r"无法使用|不能用|不防水|漏水|功能.{0,4}(失效|不符)|"
        r"\b(doesn.t work|not waterproof|leaks?|not functional)\b",
        r"功能.{0,4}好用|使用方便|\b(works well|works perfectly|easy to use)\b",
    ),
    "PACKAGING": (
        r"包装.{0,6}(破|差|简陋)|包装盒.{0,4}损|"
        r"\b(packaging.{0,10}(damaged|poor|broken)|poor packaging)\b",
        r"包装.{0,4}(完好|精美)|\b(well packaged|good packaging)\b",
    ),
    "DELIVERY": (
        r"未收到|未送达|丢件|错投|物流.{0,5}(慢|差)|配送.{0,5}(慢|迟)|"
        r"\b(late delivery|not delivered|never arrived|lost package|arrived late)\b",
        r"物流快|准时送达|\b(on time|fast delivery)\b",
    ),
    "SERVICE": (
        r"客服.{0,6}(差|慢|不回|推诿)|售后.{0,4}(差|慢)|"
        r"\b(poor service|rude support|no response)\b",
        r"客服.{0,4}(好|耐心)|\b(great service|helpful support)\b",
    ),
    "VALUE": (
        r"不值|太贵|性价比低|\b(overpriced|not worth|too expensive)\b",
        r"性价比高|物有所值|\b(good value|worth the money)\b",
    ),
}
NEGATORS = re.compile(r"(?:没有|没|并未|不存在|不会|不)[^，。；;,.!?！？]{0,3}$|\b(?:no|without|not)\s+$", re.I)


def rule_classify(reviews):
    output = []
    for review in reviews:
        mentions = []
        for clause in re.split(r"[，。；;,.!?！？\n]+", review["text"]):
            for category, (negative, positive) in PATTERNS.items():
                for sentiment, pattern in (("NEGATIVE", negative), ("POSITIVE", positive)):
                    match = re.search(pattern, clause, re.I)
                    if match and not NEGATORS.search(clause[:match.start()]):
                        quote = clause.strip()[:240]
                        if len(quote) >= 2:
                            mentions.append({"category": category, "sentiment": sentiment, "quote": quote})
        if not mentions and review["rating"] in (1, 2) and len(review["text"].strip()) >= 2:
            mentions.append({"category": "OTHER", "sentiment": "NEGATIVE", "quote": review["text"].strip()[:240]})
        output.append({"id": review["id"], "mentions": mentions[:12]})
    return output


def rating_summary(reviews):
    ratings = [r["rating"] for r in reviews if type(r.get("rating")) is int and 1 <= r["rating"] <= 5]
    return {
        "reviewCount": len(reviews), "ratedCount": len(ratings),
        "averageRating": round(sum(ratings) / len(ratings), 2) if ratings else None,
        "lowRatingCount": sum(r <= 2 for r in ratings),
        "ratingDistribution": {str(i): ratings.count(i) for i in range(1, 6)},
    }


def aggregate(reviews, classified):
    index = {row["id"]: row for row in classified}
    issues, positives = defaultdict(dict), defaultdict(dict)
    negative_ids, unclassified = set(), []
    details = []
    for review in reviews:
        mentions = index.get(review["id"], {}).get("mentions", [])
        details.append({**review, "mentions": mentions})
        if not mentions:
            unclassified.append(review["id"])
        for mention in mentions:
            category = mention["category"]
            if mention["sentiment"] == "NEGATIVE":
                negative_ids.add(review["id"])
                issues[category].setdefault(review["id"], mention["quote"])
            elif mention["sentiment"] == "POSITIVE":
                positives[category].setdefault(review["id"], mention["quote"])
    total = len(reviews)
    issue_rows = []
    review_index = {r["id"]: r for r in reviews}
    for category, evidence in issues.items():
        info = CATEGORIES[category]
        count = len(evidence)
        issue_rows.append({
            "category": category, "label": info["label"], "count": count,
            "share": round(count / total, 4) if total else None,
            "priority": "重点复核" if count >= 3 else "跟进核实",
            "owner": info["owner"], "suggestion": info["suggestion"], "verification": info["verification"],
            "evidence": [{"reviewId": rid, "quote": quote, "rating": review_index[rid]["rating"]}
                         for rid, quote in evidence.items()],
        })
    issue_rows.sort(key=lambda x: (-x["count"], x["category"]))
    positive_rows = [
        {"category": cat, "label": CATEGORIES[cat]["label"], "count": len(evidence),
         "evidence": [{"reviewId": rid, "quote": quote} for rid, quote in evidence.items()]}
        for cat, evidence in positives.items()
    ]
    positive_rows.sort(key=lambda x: (-x["count"], x["category"]))
    if not total:
        summary = "该商品在当前采集范围没有评论，暂无法判断主要问题。"
    elif issue_rows:
        summary = (f"共分析 {total} 条评论，其中 {len(negative_ids)} 条提及问题；主要涉及"
                   + "、".join(f'{i["label"]}（{i["count"]}条）' for i in issue_rows[:3]) + "。")
    else:
        summary = f"共分析 {total} 条评论，当前未识别到明确问题；这不代表商品没有质量问题。"
    return {
        **rating_summary(reviews), "negativeReviewCount": len(negative_ids),
        "unclassifiedCount": len(unclassified), "unclassifiedIds": unclassified,
        "summary": summary, "issues": issue_rows, "positives": positive_rows, "reviews": details,
        "countingNote": "同条评论可涉及多个方面；每个方面每条评论只计一次，占比=该方面问题评论数/本次分析评论数。评论比例不等于商品缺陷率。",
    }


def representative_reviews(reviews, limit):
    """Round-robin store/SKU groups so a large shop cannot hide other variants."""
    groups = defaultdict(lambda: defaultdict(list))
    for row in sorted(reviews, key=lambda r: (r.get("businessDate") or "", r.get("createdAt") or "", r["id"]), reverse=True):
        groups[row.get("storeId", "")][row.get("sku") or ""].append(row)
    queues = {}
    for store, variants in groups.items():
        queue = []
        for offset in range(max(len(rows) for rows in variants.values())):
            for sku in sorted(variants):
                if offset < len(variants[sku]):
                    queue.append(variants[sku][offset])
        queues[store] = queue
    selected = []
    for offset in range(max((len(rows) for rows in queues.values()), default=0)):
        for store in sorted(queues):
            if offset < len(queues[store]):
                selected.append(queues[store][offset])
                if len(selected) >= limit:
                    return selected
    return selected


def scope_breakdown(available, selected):
    selected_ids = {r["id"] for r in selected}
    shops, variants = {}, {}
    for row in available:
        sid = row.get("storeId", "")
        shop = shops.setdefault(sid, {"storeId": sid, "storeName": row.get("storeName", sid),
                                      "availableReviewCount": 0, "analyzedReviewCount": 0})
        variant = variants.setdefault(row.get("sku"), {"sku": row.get("sku"), "color": row.get("color"),
                                                       "size": row.get("size"), "availableReviewCount": 0,
                                                       "analyzedReviewCount": 0})
        for item in (shop, variant):
            item["availableReviewCount"] += 1
            item["analyzedReviewCount"] += row["id"] in selected_ids
    return {"storeBreakdown": list(shops.values()), "variantBreakdown": list(variants.values())}


def customer_suggestions(classified, reviews):
    index = {r["id"]: r for r in reviews}
    grouped = defaultdict(list)
    for row in classified:
        for suggestion in row.get("suggestions", []):
            source = index[row["id"]]
            grouped[suggestion["category"]].append({
                "reviewId": row["id"], "quote": suggestion["quote"],
                "storeId": source.get("storeId"), "storeName": source.get("storeName"), "sku": source.get("sku"),
            })
    return [{"category": cat, "suggestion": CATEGORIES[cat]["label"] + "相关顾客建议（原文）", "evidence": evidence}
            for cat, evidence in grouped.items()]


SUPPLIER_TOPICS = {
    "SIZE_FIT": ("尺码或版型不够合身", "建议复核实际尺寸与尺码表，并完善选码说明。"),
    "MATERIAL": ("面料或穿着体验不够理想", "建议核对面料表现，针对反馈的问题确认改善方案。"),
    "WORKMANSHIP": ("做工或耐用性存在问题", "建议检查相关工艺，并加强出货检查。"),
    "COLOR_APPEARANCE": ("颜色或外观与预期不符", "建议核对实物与确认样，并同步检查商品图片和描述。"),
    "FUNCTION": ("部分功能或使用体验未达预期", "建议复核相关功能，并确认产品或使用说明是否需要调整。"),
    "PACKAGING": ("包装保护不够到位", "建议核对包装方案，并与仓储物流同事确认改善措施。"),
    "DELIVERY": ("物流交付存在问题", "建议与履约同事核对发货和配送情况，跟进处理。"),
    "SERVICE": ("客服或售后体验不够理想", "建议由客服同事复核处理过程，并完善服务流程。"),
    "VALUE": ("商品性价比未达预期", "建议与采购、商品运营共同评估产品配置与定价。"),
    "OTHER": ("商品体验存在需要进一步核实的问题", "建议先确认具体情况，再协商处理方案。"),
}


def supplier_issue_summary(issue):
    """Turn fallback evidence into a short problem description, without quoting it."""
    category = issue.get("category", "OTHER")
    text = "；".join(e.get("quote", "") for e in issue.get("evidence", []))
    if category == "SIZE_FIT":
        small = re.search(r"偏小|略小|太小|太紧|too small|too tight|runs? small", text, re.I)
        large = re.search(r"偏大|略大|太大|太松|too large|too loose|runs? large", text, re.I)
        if small and large:
            return "客户反馈尺码有偏小或偏大的情况，合身度需要复核。"
        if small:
            return "部分客户反映尺码偏小。"
        if large:
            return "部分客户反映尺码偏大。"
    if category == "WORKMANSHIP":
        if re.search(r"缝线.{0,8}破损", text):
            return "部分客户反映衣物有缝线破损。"
        if re.search(r"开线|脱线|seam.{0,10}(ripped|split)", text, re.I):
            return "部分客户反映衣物出现开线或脱线。"
        if re.search(r"缝线|接缝|线头|seam|threads", text, re.I):
            return "部分客户反映缝线或接缝的做工不够理想。"
    problem, _ = SUPPLIER_TOPICS.get(category, SUPPLIER_TOPICS["OTHER"])
    return f"部分客户反映{problem}。"


def supplier_brief(report):
    """Supplier-facing prose; review evidence stays in the analysis report."""
    product = report["product"]
    lines = [
        "商品评论改进沟通稿",
        f'商品：{product["name"]}；SPU：{product.get("spu") or "待确认"}',
        "",
        "您好，我们整理了这款商品的客户反馈，想请协助核实以下情况：",
    ]
    grounded = report.get("synthesisVerification") == "MODEL_GROUNDED"
    findings = {item["category"]: item["finding"] for item in report.get("findings", [])}
    improvements = report.get("improvements", [])
    issues = report.get("issues", [])
    for number, issue in enumerate(issues, 1):
        category = issue.get("category", "OTHER")
        problem = findings.get(category) if grounded else None
        problem = problem or supplier_issue_summary(issue)
        action = next((i["action"] for i in improvements if i.get("category") == category), None) if grounded else None
        action = action or SUPPLIER_TOPICS.get(category, SUPPLIER_TOPICS["OTHER"])[1]
        lines.append(f'{number}. {issue["label"]}：{problem.rstrip("。；; ")}。{action}')
    issue_categories = {i.get("category") for i in issues}
    suggestions = [s for s in report.get("customerSuggestions", []) if s.get("category") not in issue_categories]
    if grounded:
        for number, suggestion in enumerate(suggestions, len(issues) + 1):
            lines.append(f'{number}. {suggestion["suggestion"]}')
    elif suggestions:
        labels = "、".join(CATEGORIES.get(s.get("category"), CATEGORIES["OTHER"])["label"] for s in suggestions)
        lines.append(f"另有客户对{labels}提出建议，请协助确认具体需求后评估调整。")
    if not issues and not suggestions:
        lines.append("目前未发现明确的集中问题，暂不提出具体整改要求，请继续关注后续反馈。")
    else:
        lines.extend(["", "请协助核实具体原因，并反馈可行的改进方案和预计完成时间，方便我们跟进确认。谢谢！"])
    if report.get("sampled"):
        lines.extend(["", f'本次分析 {report["reviewCount"]}/{report["availableReviewCount"]} 条评论，以上仅为已分析样本的反馈。'])
    elif report.get("coverage") != "COMPLETE":
        lines.extend(["", "以上仅为本次已采集评论的反馈。"])
    return "\n".join(lines)
