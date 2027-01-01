"""Stateless labels for the local reader. No orders, incident clearance or extra account details."""
from __future__ import annotations

SHORT_LOSS={"SHORT_SHRANK_CHECK_BOTH_LEGS","SHORT_DISAPPEARED_CHECK_BOTH_LEGS",
            "EXTERNAL_SPOT_NO_VISIBLE_SHORT","SPOT_WITHOUT_OBSERVED_SHORT"}
SPOT_LOSS={"SPOT_GONE_SHORT_REMAINS","PREVIOUS_SPOT_NOW_UNKNOWN","SPOT_REDUCED_CHECK_REMAINING_SHORT"}
MARGIN={"LIQUIDATION_NEAR","LOW_COVERAGE","HIGH_MM_USAGE","PM_AT_OR_BELOW_120",
        "NO_FREE_MARGIN","TWO_FOLD_REACHES_REPORTED_LIQ","PM_NEGATIVE_BALANCE"}
RESERVE={"BORROWED_COIN_REVIEW","INVERSE_PRINCIPAL_DEFICIT","INVERSE_RESERVE_THIN",
         "INVERSE_RESERVE_UNKNOWN","PREFUND_SCENARIO_SHORTFALL","VERIFY_ISOLATED_ALLOCATION"}
ACTION={"OKX_LIQUIDATION","OKX_CLAW_BACK","OKX_ADL","MAY_ALREADY_BE_LIQUIDATED",
        "PLATFORM_LIQ","PLATFORM_ADL","VENUE_LIQ","VENUE_ADL"}
RISES={"5S","60S","5M","1H","AFTER_GAP","ONE_UPDATE"}


def describe(channel,kind,item,accounts):
    """Tags supplement, never replace, the original reader row and priority."""
    simulated=channel.startswith("demo_") or item.get("simulation") is True
    name=channel.removeprefix("demo_")
    is_account=channel in accounts or name in ("account","account_stream")
    is_mark=channel=="marks" or channel.startswith("scout_")
    flags=[]
    def add(flag):
        if flag not in flags:
            flags.append(flag)

    phase=item.get("phase")
    if (kind in ("STALE","FAILED","INTERRUPTED") or phase in ("GAP","MISSING_UPDATES")
            or item.get("state") in ("DATA_GAP","UNAVAILABLE","GAP") or item.get("gaps")
            or item.get("stale") or item.get("had_gap") or item.get("public_status")=="DATA_GAP"):
        add("CHECK_DATA_GAP")
    if kind in ("FINISHED","ENDED","INTERRUPTED","FAILED") or phase in ("STOPPED","END"):
        add("OBSERVATION_ENDED")
    if kind=="RECEIVING_AGAIN" or phase=="DATA_RESUMED":
        add("RECEIVING_ONLY")
    if kind=="LOCAL_COMPARISON" or is_account and item.get("source")=="LOCAL_COMPARISON":
        origin="SNAPSHOT_COMPARISON"
        add("OLD_ESTIMATE_ONLY")
        if item.get("push_pending") or item.get("pending_recheck"):
            add("RECHECK_ACCOUNT")
        for r in (item.get("rows") or item.get("linked") or {}).values():
            alerts=set(r.get("alerts",r.get("check",())))
            if alerts&{"SAMPLED_LINE_CROSS","REPORTED_LEVEL_REACHED"}:
                add("ESTIMATE_REACHED")
            if alerts&{"SAMPLED_NEAR_LINE","NEAR_REPORTED_LEVEL"}:
                add("NEAR_ESTIMATE")
            if alerts&{"PEAK_ABOVE_SNAPSHOT","MARK_ROSE"}:
                add("UPWARD_MARK")
            if alerts&{"LIQ_ESTIMATE_UNKNOWN","NO_REPORTED_LINE"}:
                add("UNKNOWN_THRESHOLD")
            if r.get("state") in ("NOT_SUBSCRIBED","MISSING_MARK"):
                add("UNOBSERVED_MARK")
    elif is_account and kind=="ROW":
        if phase=="PUSH" or channel=="demo_account_stream" and item.get("messages"):
            origin="ACCOUNT_PUSH"
            add("RECHECK_ACCOUNT")
            payload=item["messages"] if channel=="demo_account_stream" else [item.get("notification",{})]
            checks={c for notice in payload for c in notice.get("check",())}
            if checks&ACTION:
                add("VENUE_RISK_EVENT")
            if checks&{"SHORT_DOWN_OR_CLOSED","FLAT_RECHECK_SPOT","ZERO_RECHECK_BOTH_LEGS"}:
                add("RECHECK_BOTH_LEGS")
            if checks&{"SHORT_UP_CHECK_BACKING","REPORTED_LINE_NEAR","ADL_PRIORITY"}:
                add("MARGIN_OR_ADL")
        elif item.get("source") in ("LOCAL","GET","PUBLIC_ADDRESS") or phase=="SNAPSHOT" or channel=="demo_account":
            origin="LOCAL_MIRROR" if name=="Local" else "ACCOUNT_SNAPSHOT"
            warnings={x.get("code") for x in item.get("warnings",[]) if isinstance(x,dict)}
            if warnings&SHORT_LOSS:
                add("CHECK_REMAINING_LONG")
            if warnings&SPOT_LOSS:
                add("CHECK_REMAINING_SHORT")
            if warnings&ACTION:
                add("VENUE_RISK_EVENT")
            if warnings&MARGIN:
                add("CHECK_MARGIN")
            if warnings&RESERVE:
                add("CHECK_COLLATERAL")
            if warnings&{"ADL_PRIORITY","ADL_RISING"}:
                add("CHECK_ADL")
            if "ADVERSE_MOVE_SINCE_READ" in warnings:
                add("UPWARD_MARK")
            if "QUANTITY_MISMATCH" in warnings:
                add("RECHECK_BOTH_LEGS")
            if warnings&{"SNAPSHOT_SKEW","PRIOR_READ_GAP"} or item.get("pending_recheck") or item.get("raced_update"):
                add("RECHECK_ACCOUNT")
        else:
            origin="ACCOUNT_READER"
        if "CHECK_DATA_GAP" in flags:
            add("ACCOUNT_VISIBILITY_UNCERTAIN")
    elif kind=="ROW" and is_mark:
        origin="PUBLIC_MARK"
        hit=set(item.get("criteria",()))
        if hit&RISES:
            add("UPWARD_MARK")
        if "MARK_INDEX" in hit:
            diff=item.get("mark_index")
            if isinstance(diff,(int,float)) and not isinstance(diff,bool) and diff:
                add("MARK_ABOVE_INDEX" if diff>0 else "MARK_BELOW_INDEX")
            else:
                add("UNKNOWN_SPREAD")
        if "AFTER_GAP" in hit:
            add("CHECK_DATA_GAP")
    elif kind=="ROW":
        origin="PUBLIC_MARKET"
        if name in ("listing","korea"):
            add("VERIFY_ANNOUNCEMENT")
        if name=="depth" and item.get("review"):
            add("REVIEW_LIQUIDITY")
    else:
        origin="SESSION"
    if is_account and kind=="STALE":
        add("ACCOUNT_VISIBILITY_UNCERTAIN")
    if simulated:
        add("DEMO_ONLY")
    return dict(origin=origin,tags=flags,clears_nothing=True,liquidation_confirmed=False)
