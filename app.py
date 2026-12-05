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


def _get_worksheet():
    import gspread
    from google.oauth2.service_account import Credentials

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(
        st.secrets["gcp_service_account"], scopes=scopes
    )
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(str(st.secrets["SHEET_ID"]).strip())
    return sh.sheet1


def load_state():
    if "gcp_service_account" in st.secrets and "SHEET_ID" in st.secrets:
        ws = _get_worksheet()
        raw = ws.acell("A1").value
        if raw:
            return json.loads(raw)
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"sow_text": "", "actions": [], "history": []}


def save_state(state):
    if "gcp_service_account" in st.secrets and "SHEET_ID" in st.secrets:
        ws = _get_worksheet()
        ws.update("A1", [[json.dumps(state)]])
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
    prompt = f"""
You are a Delivery Governance & Meeting Intelligence Agent.
Analyze the NEW MEETING
