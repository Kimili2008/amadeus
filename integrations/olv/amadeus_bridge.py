"""Amadeus bridge for Open-LLM-VTuber (tested against OLV v1.2.1).

Adds two local-only HTTP endpoints to the OLV server so the Amadeus core can make
the character speak an exact, already-approved line in the browser session that
is already open (voice through OLV's configured TTS, expression on the Live2D
model, text in the chat panel):

    GET  /amadeus/status  -> {"ok": true, "clients": N, "busy": bool}
    POST /amadeus/speak   {"text": "[joy] ...", "wait_s": 20}
                          -> 200 {"ok": true, "client": uid}
                             409 busy (a conversation is still running)
                             503 no browser client connected

OLV keeps one session per websocket client and sends audio only to the client
that started a turn, so an external websocket client cannot reach the browser's
session. Instead this module builds the `/client-ws` route itself (same code as
OLV's `init_client_ws_route`) and keeps a reference to the WebSocketHandler, so
the speak endpoint can reuse the browser client's own ServiceContext.

This file runs inside OLV's Python environment; it is loaded by
`run_server_amadeus.py`. Nothing in OLV's own files is modified.
"""

# No `from __future__ import annotations` here: FastAPI must see real
# annotation objects (Request, WebSocket) to inject them into the handlers.

import asyncio
import json
from typing import Any
from uuid import uuid4

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}  # "testclient": FastAPI TestClient


def pick_client(ws_handler: Any) -> str | None:
    """Most recently connected client (dicts keep insertion order)."""
    uids = list(getattr(ws_handler, "client_connections", {}).keys())
    return uids[-1] if uids else None


def is_busy(ws_handler: Any, client_uid: str) -> bool:
    task = getattr(ws_handler, "current_conversation_tasks", {}).get(client_uid)
    return task is not None and not task.done()


def split_emotions(live2d_model: Any, text: str) -> tuple[str, list[Any]]:
    """Return (clean text, expression ids) using the model's own emotionMap."""
    expressions = list(live2d_model.extract_emotion(text)) if live2d_model else []
    clean = live2d_model.remove_emotion_keywords(text) if live2d_model else text
    return " ".join(clean.split()), expressions


def remember(context: Any, clean: str) -> None:
    """Put the line into the agent's memory and OLV's chat history, so a reply
    from Kimi ("why?") has the context of what was just said."""
    agent = getattr(context, "agent_engine", None)
    add = getattr(agent, "_add_message", None)
    if callable(add):
        try:
            add(clean, "assistant")
        except Exception:  # noqa: BLE001 - memory is best effort
            pass
    if getattr(context, "history_uid", None):
        from src.open_llm_vtuber.chat_history_manager import store_message

        cc = context.character_config
        store_message(
            conf_uid=cc.conf_uid, history_uid=context.history_uid, role="ai",
            content=clean, name=cc.character_name, avatar=cc.avatar,
        )  # fmt: skip


async def speak_line(ws_handler: Any, client_uid: str, text: str) -> None:
    """One proactive turn: start signal, TTS + expression, playback wait, end signal."""
    from src.open_llm_vtuber.agent.output_types import Actions, DisplayText
    from src.open_llm_vtuber.conversations.conversation_utils import finalize_conversation_turn
    from src.open_llm_vtuber.conversations.tts_manager import TTSTaskManager

    context = ws_handler.client_contexts[client_uid]
    send = ws_handler.client_connections[client_uid].send_text
    cc = context.character_config
    clean, expressions = split_emotions(context.live2d_model, text)
    tts = TTSTaskManager()
    await send(json.dumps({"type": "control", "text": "conversation-chain-start"}))
    await tts.speak(
        tts_text=clean,
        display_text=DisplayText(text=clean, name=cc.character_name, avatar=cc.avatar),
        actions=Actions(expressions=expressions or None),
        live2d_model=context.live2d_model,
        tts_engine=context.tts_engine,
        websocket_send=send,
    )
    await finalize_conversation_turn(tts_manager=tts, websocket_send=send, client_uid=client_uid)
    remember(context, clean)


def _log_failure(task: "asyncio.Task[None]") -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        from loguru import logger

        logger.error(f"Amadeus bridge: speak failed: {type(exc).__name__}: {exc}")


def add_amadeus_routes(router: Any, ws_handler: Any) -> None:
    from fastapi import Request
    from fastapi.responses import JSONResponse

    def _local(request: Request) -> bool:
        return bool(request.client) and request.client.host in LOCAL_HOSTS

    @router.get("/amadeus/status")
    async def amadeus_status(request: Request):
        if not _local(request):
            return JSONResponse({"ok": False, "error": "local only"}, status_code=403)
        uid = pick_client(ws_handler)
        return {
            "ok": True,
            "clients": len(ws_handler.client_connections),
            "busy": bool(uid and is_busy(ws_handler, uid)),
        }

    @router.post("/amadeus/speak")
    async def amadeus_speak(request: Request):
        if not _local(request):
            return JSONResponse({"ok": False, "error": "local only"}, status_code=403)
        body = await request.json()
        text = str(body.get("text", "")).strip()
        if not text:
            return JSONResponse({"ok": False, "error": "empty text"}, status_code=400)
        wait_s = min(max(float(body.get("wait_s", 20)), 0.0), 120.0)
        uid = pick_client(ws_handler)
        if uid is None:
            return JSONResponse({"ok": False, "error": "no client connected"}, status_code=503)
        waited = 0.0
        while is_busy(ws_handler, uid) and waited < wait_s:
            await asyncio.sleep(0.5)
            waited += 0.5
        if is_busy(ws_handler, uid):
            return JSONResponse({"ok": False, "error": "busy"}, status_code=409)
        # Registered as the client's conversation task, so OLV's interrupt
        # handling (Kimi starts talking) cancels it like a normal turn.
        task = asyncio.create_task(speak_line(ws_handler, uid, text))
        task.add_done_callback(_log_failure)
        ws_handler.current_conversation_tasks[uid] = task
        return {"ok": True, "client": uid}


def install_llm_actions(default_context_cache: Any = None) -> bool:
    """LLM-decided actions (see llm_actions.py): wrap the agent that already exists and every
    agent OLV creates later (character switch, per-client contexts). Only BasicMemoryAgent-like
    agents (with `_llm.chat_completion`) are wrapped; for any other agent the keyword hook in
    install_speech_intent_hook keeps working on its own. Idempotent."""
    from loguru import logger
    from src.open_llm_vtuber.agent import agent_factory

    import llm_actions

    llm_actions.log = logger
    factory = agent_factory.AgentFactory
    original = factory.create_agent
    if not getattr(original, "_amadeus_act", False):

        def create_agent_with_actions(*args: Any, **kwargs: Any) -> Any:
            agent = original(*args, **kwargs)
            _wrap_agent(agent)
            return agent

        create_agent_with_actions._amadeus_act = True  # type: ignore[attr-defined]
        factory.create_agent = staticmethod(create_agent_with_actions)
    agent = getattr(default_context_cache, "agent_engine", None)
    return _wrap_agent(agent) if agent is not None else LLM_ACTIONS["active"]


LLM_ACTIONS = {"active": False}  # True while the current agent handles actions + fallback itself


def _wrap_agent(agent: Any) -> bool:
    from loguru import logger

    import llm_actions

    try:
        ok = llm_actions.install_on_agent(agent)
    except Exception as exc:  # noqa: BLE001 - keep the keyword hook as the safety net
        logger.warning(f"Amadeus LLM actions not installed: {type(exc).__name__}: {exc}")
        ok = False
    LLM_ACTIONS["active"] = ok
    logger.info(f"Amadeus LLM actions {'enabled' if ok else 'unavailable'} for {type(agent).__name__}")
    return ok


def install_speech_intent_hook() -> bool:
    """Wrap OLV's process_user_input (typed text and ASR results both pass through it).

    While LLM actions are active (install_llm_actions), the agent's turn wrapper owns the
    keyword fallback (it runs only when the LLM emitted no action), so this hook does nothing.
    Otherwise each user utterance goes through the keyword matcher here, as before. The
    matcher only starts a daemon thread; the text and the reply are never changed. Idempotent."""
    from loguru import logger
    from src.open_llm_vtuber.conversations import conversation_utils, group_conversation, single_conversation

    original = conversation_utils.process_user_input
    if getattr(original, "_amadeus_intent", False):
        return False
    from intent import handle_user_text

    async def process_user_input_with_intent(*args: Any, **kwargs: Any) -> str:
        text = await original(*args, **kwargs)
        if LLM_ACTIONS["active"]:
            return text  # handled per turn by llm_actions (LLM action or keyword fallback)
        try:
            intent = handle_user_text(text)
            if intent is not None:
                logger.info(f"Amadeus intent: {intent.get('intent')} -> {intent.get('type')}")
        except Exception as exc:  # noqa: BLE001 - never block the conversation
            logger.warning(f"Amadeus intent hook failed: {type(exc).__name__}: {exc}")
        return text

    process_user_input_with_intent._amadeus_intent = True  # type: ignore[attr-defined]
    for module in (conversation_utils, single_conversation, group_conversation):
        module.process_user_input = process_user_input_with_intent
    return True


def init_client_ws_route_with_bridge(default_context_cache: Any) -> Any:
    """Drop-in replacement for OLV's routes.init_client_ws_route (v1.2.1)."""
    from fastapi import APIRouter, WebSocket, WebSocketDisconnect
    from loguru import logger
    from src.open_llm_vtuber.websocket_handler import WebSocketHandler

    router = APIRouter()
    ws_handler = WebSocketHandler(default_context_cache)

    @router.websocket("/client-ws")
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        client_uid = str(uuid4())
        try:
            await ws_handler.handle_new_connection(websocket, client_uid)
            await ws_handler.handle_websocket_communication(websocket, client_uid)
        except WebSocketDisconnect:
            await ws_handler.handle_disconnect(client_uid)
        except Exception as e:
            logger.error(f"Error in WebSocket connection: {e}")
            await ws_handler.handle_disconnect(client_uid)
            raise

    add_amadeus_routes(router, ws_handler)
    install_llm_actions(default_context_cache)
    install_speech_intent_hook()
    logger.info("Amadeus bridge enabled: POST /amadeus/speak, GET /amadeus/status")
    return router
