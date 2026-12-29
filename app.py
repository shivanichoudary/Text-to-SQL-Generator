"""Gradio interface for the Text-to-SQL Generator pipeline."""

from __future__ import annotations

import gradio as gr

from text_to_sql.application import generate_sql
from text_to_sql.guardrails import begin_pipeline_metadata, current_pipeline_metadata


def handle_generate(
    schema_text: str | None,
    question: str | None,
) -> tuple[str, str, str, str, str, str, str]:
    """Call the pipeline and format response fields plus separate UI metadata."""
    begin_pipeline_metadata()
    try:
        response = generate_sql(schema_text or "", question or "")
        metadata = current_pipeline_metadata()
    except Exception:
        metadata = current_pipeline_metadata()
        return (
            "",
            "We couldn't complete this request because of an unexpected app error. "
            "Please try again later. No SQL was executed.",
            "None",
            "None",
            metadata.cache_status,
            metadata.guardrail_status,
            "",
        )

    tables = "\n".join(response.tables_used) if response.tables_used else "None"
    conditions = (
        "\n".join(response.conditions_applied)
        if response.conditions_applied
        else "None"
    )
    alert = ""
    if metadata.guardrail_status == "BLOCKED":
        input_block_codes = {
            "empty_schema",
            "empty_question",
            "schema_too_large",
            "question_too_large",
            "prompt_injection",
            "destructive_request",
            "sql_injection_attempt",
            "out_of_scope",
            "schema_invalid",
        }
        if metadata.guardrail_code in input_block_codes:
            alert = (
                "⚠️ **Guardrail blocked this request before the model was called.** "
                "Read the explanation to see what input needs attention."
            )
        else:
            alert = (
                "⚠️ **Guardrail blocked the generated response.** The Output guardrail "
                "discarded the SQL and cleared metadata. "
                "Read the explanation for details."
            )
    return (
        response.sql_query,
        response.explanation,
        tables,
        conditions,
        metadata.cache_status,
        metadata.guardrail_status,
        alert,
    )


def build_demo() -> gr.Blocks:
    """Build the beginner-friendly Gradio interface without starting a server."""
    with gr.Blocks(
        title="Text-to-SQL Generator",
        analytics_enabled=False,
        fill_width=True,
    ) as demo:
        gr.Markdown(
            """
            <div id="app-header">
            <h1>Text-to-SQL Generator</h1>
            <p>Describe your tables, ask a question in plain English, and get a
            checked SQL draft. Your SQL is never run against a database.</p>
            </div>
            """
        )

        with gr.Group(elem_id="input-card"):
            gr.Markdown("### 1. Add your database schema")
            gr.Markdown(
                "Use simplified table declarations or `CREATE TABLE` statements. "
                "Include declared foreign keys for joins. Do not mix schema formats."
            )
            schema_input = gr.Textbox(
                label="Database schema",
                lines=8,
                placeholder=(
                    "CREATE TABLE users (\n"
                    "  id INTEGER, name VARCHAR(100), age INTEGER, city VARCHAR(100)\n"
                    ");"
                ),
            )

            gr.Markdown("### 2. Ask a question")
            question_input = gr.Textbox(
                label="Question in plain English",
                lines=2,
                placeholder="Show users older than 25",
                info="Define terms such as ‘recent’ with a date range when needed.",
            )
            submit = gr.Button("Generate SQL", variant="primary")

        with gr.Group(elem_id="results-card"):
            gr.Markdown("## Result")
            sql_output = gr.Code(
                label="SQL query",
                language="sql",
                interactive=False,
                lines=6,
                elem_id="sql-output",
            )
            explanation_output = gr.Textbox(
                label="Explanation",
                lines=3,
                interactive=False,
            )
            with gr.Row():
                tables_output = gr.Textbox(
                    label="Tables used",
                    lines=3,
                    interactive=False,
                )
                conditions_output = gr.Textbox(
                    label="Conditions applied",
                    lines=3,
                    interactive=False,
                )
            with gr.Row():
                cache_status_output = gr.Textbox(
                    label="Cache status",
                    interactive=False,
                )
                guardrail_status_output = gr.Textbox(
                    label="Guardrail status",
                    interactive=False,
                )
            guardrail_alert_output = gr.Markdown(elem_id="guardrail-alert")
            gr.Markdown(
                "A blank SQL result means the request needs clarification or a check "
                "failed. Read the explanation for details. SQL is never executed."
            )

        submit.click(
            fn=handle_generate,
            inputs=[schema_input, question_input],
            outputs=[
                sql_output,
                explanation_output,
                tables_output,
                conditions_output,
                cache_status_output,
                guardrail_status_output,
                guardrail_alert_output,
            ],
            show_progress="full",
        )

    return demo


demo = build_demo()


def launch_app() -> None:
    demo.launch(
        inbrowser=True,
        server_name="127.0.0.1",
        server_port=7860,
        theme=gr.themes.Soft(
            primary_hue="lime",
            secondary_hue="stone",
            neutral_hue="stone",
        ),
        css="""
        :root {
            --app-ivory: #F5F3EC;
            --app-ink: #171B1A;
            --app-forest: #26352D;
            --app-accent: #C6E6A5;
            --app-accent-hover: #A9D184;
            --app-card: #FFFFFF;
            --app-text: #202820;
            --app-muted: #69766D;
            --app-border: #E0E3DA;
            --app-success: #267A4B;
            --app-error: #C44D4D;
        }

        html, body, .gradio-container {
            background: var(--app-ivory) !important;
            color: var(--app-text) !important;
        }
        .gradio-container {
            width: min(100%, 1180px) !important;
            max-width: 1180px !important;
            margin-inline: auto !important;
            padding: 28px 28px 48px !important;
            box-sizing: border-box !important;
        }
        #app-header, #input-card, #results-card {
            width: 100% !important;
            max-width: 100% !important;
            box-sizing: border-box;
        }
        .gradio-container h1, .gradio-container h2, .gradio-container h3,
        .gradio-container label, .gradio-container p {
            color: var(--app-text);
        }
        .gradio-container p { color: var(--app-muted); line-height: 1.6; }
        .gradio-container a { color: var(--app-success) !important; }
        #input-card p, #results-card p { color: var(--app-muted) !important; }
        #input-card .info-text, #results-card .info-text {
            color: var(--app-muted) !important;
        }

        #app-header {
            width: 100%;
            box-sizing: border-box;
            margin: 4px 0 24px;
            padding: 30px 34px;
            border: 1px solid var(--app-forest);
            border-radius: 20px;
            background: var(--app-ink);
            color: var(--app-accent);
        }
        #app-header h1 {
            margin: 0 0 8px;
            color: var(--app-accent) !important;
            font-size: clamp(1.8rem, 4vw, 2.65rem);
            letter-spacing: -0.035em;
        }
        #app-header p {
            max-width: 760px;
            margin: 0;
            color: var(--app-ivory) !important;
            font-size: 1.02rem;
        }

        #input-card, #results-card {
            width: 100%;
            box-sizing: border-box;
            margin: 0 0 22px;
            padding: 24px;
            border: 1px solid var(--app-border) !important;
            border-radius: 18px !important;
            background: var(--app-card) !important;
            box-shadow: 0 8px 24px rgba(32, 40, 32, 0.045);
        }
        #input-card .styler, #input-card .form, #input-card .block,
        #input-card .wrap, #results-card .styler, #results-card .form,
        #results-card .block, #results-card .wrap {
            background: var(--app-card) !important;
            color: var(--app-text) !important;
        }
        #input-card h3, #results-card h2 {
            margin-top: 0.15rem;
            color: var(--app-forest) !important;
            letter-spacing: -0.02em;
        }
        #input-card label span, #results-card label span {
            border-radius: 6px;
            background: var(--app-accent) !important;
            color: var(--app-text) !important;
        }
        #input-card code {
            border: 1px solid var(--app-border);
            border-radius: 5px;
            background: var(--app-ivory) !important;
            color: var(--app-forest) !important;
        }
        #input-card textarea, #input-card input,
        #results-card textarea, #results-card input {
            border: 1px solid var(--app-border) !important;
            border-radius: 11px !important;
            background: var(--app-card) !important;
            color: var(--app-text) !important;
            box-shadow: none !important;
        }
        #input-card textarea:focus, #input-card input:focus,
        #results-card textarea:focus, #results-card input:focus {
            border-color: var(--app-forest) !important;
            box-shadow: 0 0 0 3px rgba(198, 230, 165, 0.48) !important;
        }
        #input-card textarea { line-height: 1.55; }
        #input-card button.primary {
            width: 100%;
            min-height: 52px;
            margin-top: 4px;
            border: 1px solid var(--app-accent) !important;
            border-radius: 12px !important;
            background: var(--app-accent) !important;
            color: var(--app-text) !important;
            font-weight: 700;
            letter-spacing: 0.01em;
            transition: background-color 140ms ease, transform 140ms ease;
        }
        #input-card button.primary:hover {
            border-color: var(--app-accent-hover) !important;
            background: var(--app-accent-hover) !important;
            transform: translateY(-1px);
        }
        #input-card button.primary:focus-visible {
            outline: 3px solid var(--app-forest) !important;
            outline-offset: 2px;
        }

        #sql-output {
            overflow: hidden;
            border: 1px solid var(--app-border) !important;
            border-radius: 13px !important;
            background: var(--app-card) !important;
        }
        #sql-output pre, #sql-output code, #sql-output [class*="cm-"] {
            background: var(--app-card) !important;
            color: var(--app-text) !important;
            font-size: 0.94rem;
            line-height: 1.65;
        }
        #sql-output .token.keyword, #sql-output .cm-keyword {
            color: var(--app-success) !important;
            font-weight: 700;
        }
        #sql-output .token.string, #sql-output .cm-string { color: var(--app-success) !important; }
        #sql-output .token.number, #sql-output .cm-number { color: var(--app-muted) !important; }

        #results-card .row { gap: 16px; }
        #results-card textarea[disabled], #results-card input[disabled] {
            opacity: 1 !important;
            color: var(--app-text) !important;
            background: var(--app-card) !important;
        }
        #results-card input[disabled] { font-weight: 650; }
        #guardrail-alert:not(:empty) {
            margin-top: 14px;
            padding: 12px 15px;
            border: 1px solid rgba(196, 77, 77, 0.25);
            border-radius: 11px;
            background: var(--app-ivory);
            color: var(--app-error) !important;
        }
        #results-card > .prose:last-child {
            margin-top: 18px;
            padding-top: 14px;
            border-top: 1px solid var(--app-border);
            font-size: 0.92rem;
        }

        @media (max-width: 760px) {
            .gradio-container {
                width: 100% !important;
                padding: 16px 14px 28px !important;
            }
            #app-header { margin-bottom: 16px; padding: 23px 20px; border-radius: 16px; }
            #input-card, #results-card { margin-bottom: 16px; padding: 18px 16px; border-radius: 15px !important; }
            #results-card .row { flex-direction: column !important; gap: 12px; }
        }
        @media (max-width: 420px) {
            .gradio-container { padding-inline: 10px !important; }
            #app-header { padding: 21px 17px; }
            #input-card, #results-card { padding: 16px 13px; }
            #sql-output pre, #sql-output code, #sql-output [class*="cm-"] { font-size: 0.85rem; }
        }
        """,
        head="""
        <style>
        :root {
            --app-ivory: #F5F3EC;
            --app-ink: #171B1A;
            --app-forest: #26352D;
            --app-accent: #C6E6A5;
            --app-accent-hover: #A9D184;
            --app-card: #FFFFFF;
            --app-text: #202820;
            --app-muted: #69766D;
            --app-border: #E0E3DA;
            --app-success: #267A4B;
            --app-error: #C44D4D;
        }
        html, body { background: var(--app-ivory) !important; }
        .gradio-container {
            width: 100% !important;
            max-width: 1180px !important;
            margin: 0 auto !important;
            padding: 28px !important;
            box-sizing: border-box !important;
            background: var(--app-ivory) !important;
        }
        .gradio-container > .main.app {
            width: 100% !important;
            max-width: 100% !important;
            padding: 0 !important;
            box-sizing: border-box !important;
        }
        .gradio-container > .main.app > .wrap,
        .gradio-container > .main.app > .wrap > main.contain,
        .gradio-container > .main.app > .wrap > main.contain > .column {
            width: 100% !important;
            max-width: 100% !important;
        }
        @media (max-width: 760px) {
            .gradio-container { padding: 16px 14px 28px !important; }
        }
        @media (max-width: 420px) {
            .gradio-container { padding: 14px 10px 24px !important; }
        }
        </style>
        """,
    )


if __name__ == "__main__":
    launch_app()
