"""
Main agent file.
"""

import os
import sys

# Official Anthropic SDK, sends the conversation, tool definitions to Claude.
import anthropic

from scraper import MercariScraper, ScraperError
from prompts import SYSTEM_PROMPT
from tools import TOOLS, execute_tool

MODEL = "claude-sonnet-5-5"
MAX_TOKENS = 16000
MAX_TURNS = 10

class AgentError(Exception):
    """Used for situations when Claude stops for a reason the loop cannot continue from."""


def _run_tools(scraper, content) -> list[dict]:
    """Run every tool call in one response.
    
    Parameters:
        scraper: web scraper
        content: content blocks of the response, including the tool calls

    Returns:
        A list of tool_result blocks, one for each tool call.
    """
    results = []
    
    for block in content:
        if block.type != "tool_use":
            continue
    
        _log(f"  tool {block.name} {block.input}")

        content_text, is_error = execute_tool(scraper, block.name, block.input)
        
        _log(f"  -> {'ERROR' if is_error else 'ok'}: {content_text[:150]}")

        results.append({"type": "tool_result", "tool_use_id": block.id, "content": content_text, "is_error": is_error})
    
    return results


def _final_text(response) -> str:
    """Join response text blocks, skips thinking and tool blocks.

    Raises:
        AgentError: Response has no text.
    """
    result = ""
    for block in response.content:
        if block.type == "text":
            result += block.text
    
    if not result.strip():
        raise AgentError("Model returned an empty answer.")
    
    return result


def _log(message: str) -> None:
    """Print to stderr so stdout carries the final answer."""
    print(message, file=sys.stderr)


def run_agent(client, scraper, user_request: str) -> str:
    """Run the tool call loop until model gives recommendations.

    Params:
        client: Anthropic client
        scraper: MercariScraper that the tools use
        user_request: what the user wants to buy

    Returns:
        Final answer as text

    Raises:
        AgentError: Model stopped without finishing.
    """
    messages = [{"role": "user", "content": user_request}]
    
    for turn in range(MAX_TURNS):
        response = client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            output_config={"effort": "medium"},
        )
        
        _log(
            (
                f"turn: {turn} | "
                f"stop_reason: {response.stop_reason} | "
                f"input_tokens: {response.usage.input_tokens} | "
                f"output_tokens: {response.usage.output_tokens}"
            )
        )
        
        # History needs to hold the full response since the API is stateless. Each
        # tool result follows tool call, thinking blocks need to be sent back unchanged,
        # so keep every block.
        messages.append({"role": "assistant", "content": response.content})

        match response.stop_reason:
            case "end_turn":
                return _final_text(response)
            case "tool_use":
                # Results go back together in a single user message.
                result = _run_tools(scraper, response.content)
                messages.append({"role": "user", "content": result}) # type: ignore
            case _:
                raise AgentError(f"Stop reason: {response.stop_reason}")
    
    # Turn limit reached. tool_choice "none" blocks further tool calls, so model
    # answers with what it has and current work is saved.
    response = client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
                output_config={"effort": "medium"},
                tool_choice={"type": "none"},
    )
    
    # Any other stop reason means the answer is cut off or missing.
    if response.stop_reason != "end_turn":
        raise AgentError(f"Stop reason after turn limit: {response.stop_reason}")
    
    return _final_text(response)


if __name__ == "__main__":
    request = " ".join(sys.argv[1:]) if sys.argv[1:] else input("Give instructions to the agent.")
    _log(request)
    request = request.strip()
    
    if not request:
        sys.exit(1)

    try:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            _log("Set ANTHROPIC_API_KEY before running.")
            sys.exit(1)
        client = anthropic.Anthropic()
        
        with MercariScraper() as scraper:
            print(run_agent(client, scraper, request))
            
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
        _log(e.message)
        sys.exit(1)
    except (AgentError, ScraperError) as e:
        _log(str(e))
        sys.exit(1)

