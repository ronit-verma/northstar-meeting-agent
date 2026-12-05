import json
import os
from datetime import datetime
import pandas as pd
import streamlit as st
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

# --- 1. STRUCTURED OUTPUT SCHEMA ---
class PriorActionUpdate(BaseModel):
    action_id: str
    description: str
    owner: str
    original_deadline: str
    new_deadline: str
    status: str = Field(description="Completed, Completed Late, In Progress, Slipped (Forecast), or Blocked")
    variance_days: int = Field(description="Calendar days late or slipped (0 if on time/early, negative if early)")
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
    deviation_type: str = Field(description="Scope, Timeline/Dependency, or Assumption/Constraint")
    severity: str = Field(description="Low, Medium, or High")
    summary: str
    sow_reference: str
    status: str = Field(description="Proposed/Unapproved, Forecast Variance, Actual Variance, or Watch")
    recommended_action: str

class MeetingAnalysisResult(BaseModel):
    meeting_title: str
    meeting_date: str
    executive_summary: str
    prior_action_updates: list[PriorActionUpdate]
    new_actions: list[NewActionItem]
    todos: list[TodoItem]
    sow_deviations: list[SowDeviation]

# --- 2. PERSISTENT STORAGE HELPERS (Google Sheets or Local Fallback) ---
STATE_FILE = "project_state.json"

def load_state():
    if "gcp_service_account" in st.secrets and "SHEET_ID" in st.secrets:
        import gspread
        from google.oauth2.service_account import Credentials
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_info(st.secrets["gcp_service_account"], scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(st.secrets["SHEET_ID"])
        ws = sh.sheet1
        raw = ws.acell("A1").value
        if raw:
            return json.loads(raw)
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"sow_text": "", "actions": [], "history": []}

def save_state(state):
    if "gcp_service_account" in st.secrets and "SHEET_ID" in st.secrets:
        import gspread
        from google.oauth2.service_account import Credentials
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_info(st.secrets["gcp_service_account"], scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(st.secrets["SHEET_ID"])
        ws = sh.sheet1
        ws.update("A1", [[json.dumps(state)]])
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)

# --- 3. AGENT REASONING ENGINE ---
def analyze_transcript(api_key: str, sow_text: str, current_actions: list, transcript_text: str) -> MeetingAnalysisResult:
    client = genai.Client(api_key=api_key)
    prompt = f"""
You are a Delivery Governance & Meeting Intelligence Agent.
Analyze the NEW MEETING TRANSCRIPT against the authoritative STATEMENT OF WORK (SOW) and the EXISTING ACTION LEDGER from previous meetings.

Rules:
1. Reconcile EVERY open/pending item in EXISTING ACTION LEDGER against the new transcript. Calculate exact calendar day variance (actual lateness vs. forecast movement).
2. Extract all net-new Actions (assign sequential IDs continuing from existing IDs, e.g., ACT-009) with single accountable Owner, Deadline, Dependencies, and linked SOW section.
3. Extract general TODOs / open questions (like unapproved scope questions) separately from committed Actions.
4. Compare all discussions, scope requests, and date shifts against the SOW. Distinguish clearly between:
   - Actual variance (already occurred)
   - Forecast variance (projected date shift, not a formal baseline change)
   - Proposed out-of-scope changes (not authorized without written change approval)
5. Never invent facts or approve scope changes unless explicitly signed off per the SOW's Change Control rules.

=== STATEMENT OF WORK (BASELINE) ===
{sow_text}

=== EXISTING ACTION LEDGER ===
{json.dumps(current_actions, indent=2)}

=== NEW MEETING TRANSCRIPT ===
{transcript_text}
"""
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=MeetingAnalysisResult,
            temperature=0.1,
        ),
    )
    return MeetingAnalysisResult.model_validate_json(response.text)

# --- 4. STREAMLIT WEB UI ---
st.set_page_config(page_title="SOW & Action Tracker Agent", layout="wide")
st.title("📋 Meeting Action & SOW Deviation Agent")

state = load_state()

with st.sidebar:
    st.header("⚙️ Project Setup")
    api_key = st.secrets.get("GEMINI_API_KEY", "") or st.text_input("Gemini API Key", type="password")

    st.subheader("1. Baseline SOW")
    sow_input = st.text_area("Paste Statement of Work (Markdown/Text)", value=state.get("sow_text", ""), height=250)
    if st.button("Save SOW Baseline"):
        state["sow_text"] = sow_input
        save_state(state)
        st.success("SOW Baseline saved!")

    if st.button("Reset Action Ledger (New Project)"):
        state["actions"] = []
        state["history"] =
