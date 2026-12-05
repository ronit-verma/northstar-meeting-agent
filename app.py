import json
import os
from datetime import datetime
import pandas as pd
import streamlit as st
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field


class PriorActionUpdate(BaseModel):
    action_id: str
    description: str
    owner: str
    original_deadline: str
    new_deadline: str
    status: str = Field(
        description="Completed, Completed Late, In Progress, Slipped (Forecast), or Blocked"
    )
    variance_days: int = Field(
        description="Calendar days late or slipped (0 if on time/early, negative if early)"
    )
    notes: str


class NewActionItem(BaseModel):
    action_id: str
    description: str
    owner: str
    deadline: str
    dependencies: str
    linked_sow_section: str


class TodoItem(BaseModel):
    todo_id: str
    description: str
    context: str


class SowDeviation(BaseModel):
    deviation_type: str = Field(
        description="Scope, Timeline/Dependency, or Assumption/Constraint"
    )
    severity: str = Field(description="Low, Medium, or High")
    summary: str
    sow_reference: str
    status: str = Field(
        description="Proposed/Unapproved, Forecast Variance, Actual Variance, or Watch"
    )
    recommended_action: str


class MeetingAnalysisResult(BaseModel):
    meeting_title: str
    meeting_date: str
    executive_summary: str
    prior_action_updates: list[PriorActionUpdate]
    new_actions: list[NewActionItem]
    todos: list[TodoItem]
    sow_deviations: list[SowDeviation]


STATE_FILE = "project_state.json"

SOW_HEADERS = ["updated_at", "sow_text"]
ACTION_HEADERS = [
    "action_id",
    "description",
    "owner",
    "original_deadline",
    "current_deadline",
    "status",
    "variance_days",
    "notes",
    "last_updated",
]
HISTORY_HEADERS = [
    "processed_at",
    "meeting_date",
    "meeting_title",
    "executive_summary",
    "result_json",
]
DEVIATION_HEADERS = [
    "processed_at",
    "meeting_date",
    "meeting_title",
    "deviation_type",
    "severity",
    "summary",
    "sow_reference",
    "status",
    "recommended_action",
]


def _get_or_create_ws(sh, title: str, headers: list[str]):
    try:
        ws = sh.worksheet(title)
    except Exception:
        ws = sh.add_worksheet(title=title, rows=200, cols=max(10, len(headers) + 2))
    existing = ws.get_all_values()
    if not existing:
        ws.append_row(headers)
    elif existing[0] != headers:
        ws.update(f"A1:{chr(64 + len(headers))}1", [headers])
    return ws


def _sheets_enabled() -> bool:
    return "gcp_service_account" in st.secrets and "SHEET_ID" in st.secrets


def _get_spreadsheet():
    import gspread
    from google.oauth2.service_account import Credentials

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(
        st.secrets["gcp_service_account"], scopes=scopes
    )
    gc = gspread.authorize(creds)
    return gc.open_by_key(str(st.secrets["SHEET_ID"]).strip())


def load_state():
    if _sheets_enabled():
        sh = _get_spreadsheet()
        sow_ws = _get_or_create_ws(sh, "SOW", SOW_HEADERS)
        act_ws = _get_or_create_ws(sh, "Action_Ledger", ACTION_HEADERS)
        hist_ws = _get_or_create_ws(sh, "Meeting_History", HISTORY_HEADERS)
        dev_ws = _get_or_create_ws(sh, "Deviations", DEVIATION_HEADERS)

        sow_rows = sow_ws.get_all_records()
        sow_text = sow_rows[-1]["sow_text"] if sow_rows else ""

        actions = act_ws.get_all_records()
        for a in actions:
            try:
                a["variance_days"] = int(a.get("variance_days", 0) or 0)
            except ValueError:
                a["variance_days"] = 0

        history = []
        for row in hist_ws.get_all_records():
            raw_json = row.get("result_json", "")
            if raw_json:
                try:
                    history.append(
                        {
                            "processed_at": row.get("processed_at", ""),
                            "result": json.loads(raw_json),
                        }
                    )
                except json.JSONDecodeError:
                    pass

        deviations = dev_ws.get_all_records()

        return {
            "sow_text": sow_text,
            "actions": actions,
            "history": history,
            "deviations": deviations,
        }

    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("deviations", [])
            return data

    return {"sow_text": "", "actions": [], "history": [], "deviations": []}


def save_sow_to_storage(state: dict):
    now_iso = datetime.now().isoformat()
    if _sheets_enabled():
        sh = _get_spreadsheet()
        sow_ws = _get_or_create_ws(sh, "SOW", SOW_HEADERS)
        sow_ws.clear()
        sow_ws.append_row(SOW_HEADERS)
        sow_ws.append_row([now_iso, state.get("sow_text", "")])
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def save_ledger_and_meeting(
    state: dict, processed_at: str, result: MeetingAnalysisResult
):
    if _sheets_enabled():
        sh = _get_spreadsheet()
        act_ws = _get_or_create_ws(sh, "Action_Ledger", ACTION_HEADERS)
        hist_ws = _get_or_create_ws(sh, "Meeting_History", HISTORY_HEADERS)
        dev_ws = _get_or_create_ws(sh, "Deviations", DEVIATION_HEADERS)

        # Rewrite Action_Ledger cleanly as structured rows
        act_rows = [ACTION_HEADERS]
        for a in state.get("actions", []):
            act_rows.append(
                [
                    a.get("action_id", ""),
                    a.get("description", ""),
                    a.get("owner", ""),
                    a.get("original_deadline", ""),
                    a.get("current_deadline", ""),
                    a.get("status", ""),
                    int(a.get("variance_days", 0) or 0),
                    a.get("notes", ""),
                    a.get("last_updated", processed_at),
                ]
            )
        act_ws.clear()
        act_ws.update(f"A1:I{len(act_rows)}", act_rows)

        # Append meeting row to Meeting_History
        hist_ws.append_row(
            [
                processed_at,
                result.meeting_date,
                result.meeting_title,
                result.executive_summary,
                json.dumps(result.model_dump()),
            ]
        )

        # Append deviation rows to Deviations
        for d in result.sow_deviations:
            dev_ws.append_row(
                [
                    processed_at,
                    result.meeting_date,
                    result.meeting_title,
                    d.deviation_type,
                    d.severity,
                    d.summary,
                    d.sow_reference,
                    d.status,
                    d.recommended_action,
                ]
            )

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def reset_project_storage(state: dict):
    state["actions"] = []
    state["history"] = []
    state["deviations"] = []
    if _sheets_enabled():
        sh = _get_spreadsheet()
        act_ws = _get_or_create_ws(sh, "Action_Ledger", ACTION_HEADERS)
        hist_ws = _get_or_create_ws(sh, "Meeting_History", HISTORY_HEADERS)
        dev_ws = _get_or_create_ws(sh, "Deviations", DEVIATION_HEADERS)
        act_ws.clear()
        act_ws.append_row(ACTION_HEADERS)
        hist_ws.clear()
        hist_ws.append_row(HISTORY_HEADERS)
        dev_ws.clear()
        dev_ws.append_row(DEVIATION_HEADERS)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def analyze_transcript(
    api_key: str,
    sow_text: str,
    current_actions: list,
    transcript_text: str,
    model_name: str = "gemini-3.8-flash",
) -> MeetingAnalysisResult:
    client = genai.Client(api_key=api_key.strip())
    prompt_parts = [
        "You are a Delivery Governance & Meeting Intelligence Agent.",
        "Analyze the NEW MEETING TRANSCRIPT against the authoritative STATEMENT OF WORK (SOW) and the EXISTING ACTION LEDGER from previous meetings.",
        "Rules:",
        "1. Reconcile EVERY open/pending item in EXISTING ACTION LEDGER against the new transcript. Calculate exact calendar day variance (actual lateness vs. forecast movement).",
        "2. Extract all net-new Actions (assign sequential IDs continuing from existing IDs, e.g., ACT-009) with single accountable Owner, Deadline, Dependencies, and linked SOW section.",
        "3. Extract general TODOs / open questions (like unapproved scope questions) separately from committed Actions.",
        "4. Compare all discussions, scope requests, and date shifts against the SOW. Distinguish clearly between actual variance, forecast variance, and proposed out-of-scope changes.",
        "5. Never invent facts or approve scope changes unless explicitly signed off per the SOW's Change Control rules.",
        "=== STATEMENT OF WORK (BASELINE) ===",
        sow_text,
        "=== EXISTING ACTION LEDGER ===",
        json.dumps(current_actions, indent=2),
        "=== NEW MEETING TRANSCRIPT ===",
        transcript_text,
    ]
    prompt = "\n".join(prompt_parts)
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=MeetingAnalysisResult,
            temperature=0.1,
        ),
    )
    return MeetingAnalysisResult.model_validate_json(response.text)


st.set_page_config(page_title="SOW & Action Tracker Agent", layout="wide")
st.title("📋 Meeting Action & SOW Deviation Agent")

state = load_state()

with st.sidebar:
    st.header("⚙️ Project Setup")
    api_key = st.secrets.get("GEMINI_API_KEY", "") or st.text_input(
        "Gemini API Key", type="password"
    )
    model_name = st.selectbox(
        "Gemini Model",
        options=["gemini-3.8-flash", "gemini-3.5-flash-lite"],
        index=0,
    )

    st.subheader("1. Baseline SOW")
    sow_input = st.text_area(
        "Paste Statement of Work (Markdown/Text)",
        value=state.get("sow_text", ""),
        height=250,
    )
    if st.button("Save SOW Baseline"):
        state["sow_text"] = sow_input
        save_sow_to_storage(state)
        st.success("SOW Baseline saved to SOW tab!")

    if st.button("Reset Action Ledger (New Project)"):
        reset_project_storage(state)
        st.warning("Action ledger, history, and deviations cleared.")

tab1, tab2, tab3, tab4 = st.tabs(
    [
        "🎙️ Process New Transcript",
        "📊 Live Action Ledger",
        "🚨 Deviations Log",
        "📜 Meeting History",
    ]
)

with tab1:
    st.subheader("Paste Meeting Transcript")
    transcript = st.text_area(
        "Paste transcript here...",
        height=280,
        placeholder="Paste your meeting transcript with speaker names and dates...",
    )

    if st.button("Run Agent & Update Ledger", type="primary"):
        if not api_key:
            st.error(
                "Please add your free Gemini API key in Streamlit Secrets or the sidebar."
            )
        elif not state.get("sow_text"):
            st.error("Please save your Statement of Work (SOW) in the sidebar first.")
        elif not transcript.strip():
            st.error("Please paste a meeting transcript.")
        else:
            try:
                with st.spinner(
                    "Reconciling prior actions, extracting new tasks, and checking SOW deviations..."
                ):
                    result = analyze_transcript(
                        api_key,
                        state["sow_text"],
                        state["actions"],
                        transcript,
                        model_name=model_name,
                    )
                    processed_at = datetime.now().isoformat()

                    action_map = {a["action_id"]: a for a in state["actions"]}
                    for upd in result.prior_action_updates:
                        action_map[upd.action_id] = {
                            "action_id": upd.action_id,
                            "description": upd.description,
                            "owner": upd.owner,
                            "original_deadline": upd.original_deadline,
                            "current_deadline": upd.new_deadline,
                            "status": upd.status,
                            "variance_days": upd.variance_days,
                            "notes": upd.notes,
                            "last_updated": processed_at,
                        }
                    for new_act in result.new_actions:
                        action_map[new_act.action_id] = {
                            "action_id": new_act.action_id,
                            "description": new_act.description,
                            "owner": new_act.owner,
                            "original_deadline": new_act.deadline,
                            "current_deadline": new_act.deadline,
                            "status": "Open",
                            "variance_days": 0,
                            "notes": f"Deps: {new_act.dependencies} | SOW: {new_act.linked_sow_section}",
                            "last_updated": processed_at,
                        }

                    state["actions"] = list(action_map.values())
                    state["history"].append(
                        {
                            "processed_at": processed_at,
                            "result": result.model_dump(),
                        }
                    )
                    for d in result.sow_deviations:
                        state["deviations"].append(
                            {
                                "processed_at": processed_at,
                                "meeting_date": result.meeting_date,
                                "meeting_title": result.meeting_title,
                                **d.model_dump(),
                            }
                        )

                    save_ledger_and_meeting(state, processed_at, result)

                st.success(f"Processed: {result.meeting_title} ({result.meeting_date})")
                st.info(f"**Summary:** {result.executive_summary}")

                st.markdown("### 🚨 SOW Deviations & Variance Alerts")
                if result.sow_deviations:
                    st.dataframe(
                        pd.DataFrame([d.model_dump() for d in result.sow_deviations]),
                        use_container_width=True,
                    )
                else:
                    st.write("No SOW deviations detected.")

                st.markdown("### 🔄 Updates to Prior Actions")
                if result.prior_action_updates:
                    st.dataframe(
                        pd.DataFrame(
                            [u.model_dump() for u in result.prior_action_updates]
                        ),
                        use_container_width=True,
                    )
                else:
                    st.write("No prior actions to reconcile (first meeting).")

                st.markdown("### ✅ New Actions (With Owner & Deadline)")
                if result.new_actions:
                    st.dataframe(
                        pd.DataFrame([a.model_dump() for a in result.new_actions]),
                        use_container_width=True,
                    )

                st.markdown("### 📝 General TODOs & Open Questions")
                if result.todos:
                    st.dataframe(
                        pd.DataFrame([t.model_dump() for t in result.todos]),
                        use_container_width=True,
                    )
            except errors.APIError as e:
                st.error(f"Gemini API Error ({e.code}): {e.message}")
            except Exception as e:
                st.error(f"Unexpected error: {e}")

with tab2:
    st.subheader("Master Project Action Ledger")
    if state["actions"]:
        df = pd.DataFrame(state["actions"])
        st.dataframe(df, use_container_width=True)
        st.download_button(
            "Download Action Ledger (CSV)",
            df.to_csv(index=False),
            "northstar_action_ledger.csv",
            "text/csv",
        )
    else:
        st.write("No actions logged yet. Paste a transcript in the first tab to begin.")

with tab3:
    st.subheader("All Recorded SOW Deviations & Variances")
    if state.get("deviations"):
        st.dataframe(pd.DataFrame(state["deviations"]), use_container_width=True)
    else:
        st.write("No deviations recorded yet.")

with tab4:
    st.subheader("Processed Meeting Logs")
    for entry in reversed(state.get("history", [])):
        res = entry["result"]
        with st.expander(f"{res['meeting_date']} — {res['meeting_title']}"):
            st.write(res["executive_summary"])
            st.json(res)