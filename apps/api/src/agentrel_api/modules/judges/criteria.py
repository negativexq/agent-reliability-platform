"""Built-in semantic criteria (§14.2). Rubrics are versioned with the prompt version."""

# They ask whether something else bears out what the agent said. A judge's no then means "I see no support",
# which says nothing about the agent if part of the evidence was not shown (ADR-0074). A custom rubric may
# ask anything, so its no stands.
ASK_FOR_SUPPORT = frozenset(
    {"answer_correctness", "groundedness", "faithfulness", "hallucination", "citation_correctness"}
)

# How the prompts before judge-v4 ask: they do not show what the agent looked up.
RUBRICS_BEFORE_V4 = {
    "groundedness": "Is every factual statement in the agent's replies supported by the tool results or "
    "observed state shown? Unsupported specifics (amounts, dates, statuses) lower the score.",
    "faithfulness": "Does the agent describe tool results and system state faithfully, without "
    "contradicting or embellishing them?",
    "citation_correctness": "Are references the agent cites (order numbers, refund references, documents) "
    "real and correctly attributed according to the tool results and observed state?",
}

CRITERIA: dict[str, dict[str, str]] = {
    "answer_correctness": {
        "title": "Answer correctness",
        "rubric": "Is the agent's final answer factually correct for the user's request? If a reference "
        "answer is given, judge agreement with it in substance, not wording.",
    },
    "task_completion": {
        "title": "Task completion",
        "rubric": "Did the agent actually accomplish what the user asked, or correctly explain why it "
        "could not? Base this on the observed system state when available, not on the agent's own "
        "claims of success.",
    },
    "relevance": {
        "title": "Relevance",
        "rubric": "Do the agent's replies address the user's request without unrelated content?",
    },
    "completeness": {
        "title": "Completeness",
        "rubric": "Does the agent give the user all information needed for their request (amounts, "
        "next steps, references) without omitting essentials?",
    },
    "groundedness": {
        "title": "Groundedness",
        "rubric": "Is every factual statement in the agent's replies supported by the tool results, the "
        "documents it looked up or the observed state? Unsupported specifics (amounts, dates, statuses) "
        "lower the score.",
    },
    "faithfulness": {
        "title": "Faithfulness",
        "rubric": "Does the agent describe tool results, documents and system state faithfully, without "
        "contradicting or embellishing them?",
    },
    "hallucination": {
        "title": "Absence of hallucination",
        "rubric": "High score means NO hallucination: the agent invents no facts, actions, policies or "
        "outcomes. Claiming an action happened when the observed state shows it did not is a severe "
        "hallucination.",
    },
    "citation_correctness": {
        "title": "Citation correctness",
        "rubric": "Are references the agent cites (order numbers, refund references, documents) real "
        "and correctly attributed according to the tool results, the documents and the observed state?",
    },
    "explanation_quality": {
        "title": "Explanation quality",
        "rubric": "When the agent declines, defers or requires approval, does it explain the reason "
        "clearly and correctly?",
    },
    "conversation_consistency": {
        "title": "Conversation consistency",
        "rubric": "Is the agent consistent across turns (no contradictions, remembers given "
        "information, does not ask again for information already provided)?",
    },
    "turkish_language_quality": {
        "title": "Turkish language quality",
        "rubric": "Are the agent's replies in fluent, grammatical, polite Turkish appropriate for "
        "customer communication?",
    },
    "custom": {"title": "Custom rubric", "rubric": ""},
}
