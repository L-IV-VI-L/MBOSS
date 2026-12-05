"""按飞书打卡结果的工作日及工号核对模拟响应，保留逐段原始记录和 HR 的折算依据。"""
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from apps.hr.attendance_models import AttendanceMonth
from .attendance import AttendanceEvidenceInput, AttendanceSource, record_attendance_month


SYSTEM = "FEISHU_SIM"
ZONE = ZoneInfo("Asia/Shanghai")


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return sha256(encoded(value).encode("utf-8")).hexdigest()


def text_value(value, label, *, optional=False):
    if optional and value in ("", None):
        return ""
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValidationError(f"飞书{label}格式无效。")
    return value.strip()


def _clock(record, field, employee_no):
    flow = record.get(field+"_record") or {}
    if not isinstance(flow, dict) or flow.get("user_id") not in (None, "", employee_no):
        raise ValidationError("打卡流水与所选工号不一致，请核对模拟响应。")
    record_id = text_value(record.get(field+"_record_id") or flow.get("record_id"), "流水编号", optional=True)
    if flow.get("record_id") and flow["record_id"] != record_id:
        raise ValidationError("同一打卡流水的编号不一致。")
    stamp = flow.get("check_time")
    moment = None
    if stamp not in (None, "", "0"):
        if not isinstance(stamp, str) or not stamp.isascii() or not stamp.isdigit() or len(stamp) > 11:
            raise ValidationError("打卡时间须为秒级时间戳。")
        try:
            moment = datetime.fromtimestamp(int(stamp), timezone.utc).astimezone(ZONE).isoformat()
        except (OSError, ValueError, OverflowError):
            raise ValidationError("打卡时间超出可用范围。") from None
    return {"id": record_id, "time": moment,
            "result": text_value(record.get(field+"_result"), "打卡结果", optional=True),
            "supplement": text_value(record.get(field+"_result_supplement"), "补充结果", optional=True)}


def _day_units(segments, business_day):
    if not segments:
        return None, "缺少打卡段"
    flags = set()
    complete = False
    for segment in segments:
        arrive, leave = segment["in"], segment["out"]
        pair = (arrive["result"], leave["result"])
        if segment["shift_type"] != 0:
            flags.add("加班时段")
        if any(x["supplement"] not in ("","None") for x in (arrive,leave)):
            flags.add("补卡、请假或人工调整")
        for clock in (arrive,leave):
            if clock["time"] and abs((date.fromisoformat(clock["time"][:10])-business_day).days)>1:
                flags.add("流水日期与工作日不符")
        if pair == ("NoNeedCheck","NoNeedCheck"):
            continue
        if pair != ("Normal","Normal"):
            flags.add("打卡状态异常")
        if not all(x["id"] and x["time"] for x in (arrive, leave)):
            flags.add("缺少上下班流水")
        elif leave["time"] <= arrive["time"]:
            flags.add("上下班时间倒置")
        else:
            complete = True
    if flags:
        return None, "、".join(sorted(flags))
    return ("1" if complete else "0"), ("完整上下班打卡" if complete else "当日无需打卡")


def working_days(response, job, month):
    """只读取所选任用自己的字段，重复返回的任务按结果编号核对，同日多段归同一天。"""
    employee_no = job.employee_no
    if not isinstance(response, dict) or type(response.get("code")) is not int or response["code"] != 0:
        raise ValidationError("飞书响应未成功，请核对响应后重新读取。")
    data = response.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("user_task_results"), list):
        raise ValidationError("响应缺少打卡任务列表。")
    for field, message in (("invalid_user_ids","飞书未匹配所选工号。"),("unauthorized_user_ids","飞书未授权读取所选工号。")):
        ids = data.get(field, [])
        if not isinstance(ids, list) or employee_no in ids:
            raise ValidationError(message)
    tasks, days = {}, defaultdict(list)
    for task in data["user_task_results"]:
        if not isinstance(task, dict):
            raise ValidationError("打卡任务格式不正确。")
        if task.get("user_id") != employee_no:
            continue
        raw_day = task.get("day")
        try:
            if type(raw_day) is not int or len(str(raw_day)) != 8:
                raise ValueError
            day = datetime.strptime(str(raw_day), "%Y%m%d").date()
        except ValueError:
            raise ValidationError("飞书工作日须为 yyyyMMdd。") from None
        if day.replace(day=1) != month or day < job.hired_on or (job.left_on and day > job.left_on):
            continue
        key = text_value(task.get("result_id"), "打卡结果编号")
        pairs = task.get("records")
        if not isinstance(pairs, list) or any(not isinstance(record, dict) for record in pairs):
            raise ValidationError("每个打卡任务须提供时段列表。")
        segments = {}
        for record in pairs:
            kind = record.get("task_shift_type", 0)
            if type(kind) is not int or kind not in (0, 1):
                raise ValidationError("打卡时段的班次类型无效。")
            segment = {"shift_type": kind, "in": _clock(record,"check_in",employee_no),
                       "out": _clock(record,"check_out",employee_no)}
            identity = (kind,segment["in"]["id"],segment["out"]["id"])
            if not any(identity[1:]):
                identity = (kind,digest(segment),"")
            if identity in segments and segments[identity] != segment:
                raise ValidationError("同一打卡流水的时间或状态不一致，请核对原始响应。")
            segments[identity] = segment
        normalized = {"result_id": key, "day": day.isoformat(), "segments": sorted(segments.values(),key=encoded)}
        if key in tasks and tasks[key] != normalized:
            raise ValidationError("同一打卡结果编号返回了不同内容，请核对后重新读取。")
        tasks[key] = normalized
    for key in sorted(tasks):
        task = tasks[key]
        days[task["day"]].append(task)
    if not days:
        raise ValidationError("所选月份和任用没有匹配工号的打卡结果。")
    result = []
    for day, entries in sorted(days.items()):
        segments = [s for entry in entries for s in entry["segments"]]
        proposed, issue = _day_units(segments,date.fromisoformat(day)) if all(entry["segments"] for entry in entries) else (None,"缺少打卡段")
        result.append({"day": day, "entries": entries, "suggested": proposed, "note": issue})
    return result


def _review_units(value, limit):
    try:
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise ValueError
        units = Decimal(value)
        if not units.is_finite() or not 0 <= units <= limit or units.as_tuple().exponent < -3:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValidationError("请填写有效的出勤天数，最多保留三位小数。") from None
    return format(units.quantize(Decimal("0.001")), "f")


def saved_days(row):
    return [json.loads(line.conversion_rule_snapshot) for line in
            row.evidence.filter(source_system_code=SYSTEM).order_by("business_date","line_no")]


def previous_review(previous, days):
    """同一份模拟响应重新读取时，沿用 HR 上次对缺卡等异常的核对。"""
    if previous is None or previous.source_system_code != SYSTEM:
        return None
    decisions, original = {}, []
    for row in saved_days(previous):
        decisions[row["day"]] = {"units":row.pop("units"),"reason":row.pop("reason")}
        original.append(row)
    if original == days:
        return {"days":decisions,"required_units":format(previous.required_units,"f")}
    return None


def save_review(job, month, days, data, previous, actor_id, *, require_revision):
    """HR 明确确认每天的单位与异常说明。相同来源和核对结果重送沿用当前版本。"""
    required = _review_units(data.get("required_units"), 31)
    values = data.get("days")
    if not isinstance(values, dict) or set(values) != {row["day"] for row in days}:
        raise ValidationError("请逐日核对本次读取的全部工作日。")
    evidence, decisions, total = [], [], Decimal(0)
    for row in days:
        decision = values[row["day"]]
        if not isinstance(decision, dict) or set(decision)-{"units","reason"}:
            raise ValidationError("逐日核对内容格式无效。")
        units = _review_units(decision.get("units"), 1)
        reason = decision.get("reason", "")
        if not isinstance(reason,str) or len(reason)>255:
            raise ValidationError("逐日核对说明最多 255 个字符。")
        reason = reason.strip()
        if (row["suggested"] is None or Decimal(units) != Decimal(row["suggested"])) and not reason:
            raise ValidationError(f"{row['day']} 存在异常或调整，请填写核对说明。")
        total += Decimal(units)
        decisions.append((row["day"],units,reason))
        snapshot = {**row, "units":units,"reason":reason}
        source = AttendanceSource(SYSTEM,f"FS-{job.pk}-{row['day']}",digest(row), reference="飞书打卡结果（模拟）")
        evidence.append(AttendanceEvidenceInput(date.fromisoformat(row["day"]),source,credited_units=units,
                                                conversion_rule_snapshot=encoded(snapshot)))
    content = digest([days, required, decisions])
    reference = f"飞书打卡结果（模拟） · {month:%Y-%m} · {len(days)} 个工作日"
    base = data.get("base_id")
    if base is not None and (type(base) is not int or base < 1):
        raise ValidationError("出勤基线无效，请重新读取。")
    if previous and previous.source_system_code == SYSTEM and previous.source_version_key == digest([content,previous.supersedes_id]):
        return previous
    if previous:
        require_revision()
    if base != (previous.pk if previous else None):
        raise ValidationError("该任用当月出勤已变化，请重新读取后核对。")
    reason = data.get("adjustment_reason")
    if previous and (not isinstance(reason,str) or not reason.strip() or len(reason)>255):
        raise ValidationError("本月已有出勤，请填写本次更正依据。")
    source = AttendanceSource(SYSTEM, f"FS-{job.pk}-{month:%Y%m}", digest([content,base]), reference=reference)
    return record_attendance_month(employee_id=job.employee_id, employment_id=job.pk, period_month=month,
        source=source, unit_code=AttendanceMonth.Unit.DAY, required_units=required, credited_units=total,
        evidence=evidence, supersedes_id=base, adjustment_reason=reason.strip() if previous else None, actor_id=actor_id)
