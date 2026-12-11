"""ComputerUseTool 的 JSON 参数 schema（纯数据，单独存放便于维护）。"""
from __future__ import annotations

PARAMETERS = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "description": (
                "Action to perform. One of: screenshot, click, double_click, "
                "right_click, move, drag, type, press, hotkey, scroll, "
                "open, launch, get_screen_size, paste_text, activate_app, "
                "list_windows, list_apps, set_focus, activate_window, "
                "hide_app, minimize_window, kill_app, get_cursor_position, "
                "set_value, get_accessibility_tree, zoom, check_permissions, page."
            ),
            "enum": [
                "screenshot", "click", "double_click", "right_click",
                "move", "drag", "type", "press", "hotkey", "scroll",
                "open", "launch", "get_screen_size", "paste_text",
                "activate_app", "list_windows", "list_apps", "set_focus",
                "activate_window", "hide_app", "minimize_window",
                "kill_app", "get_cursor_position", "set_value",
                "get_accessibility_tree", "zoom", "check_permissions", "page",
            ],
        },
        "x": {"type": "integer", "description": "X coordinate (for click/move/drag/zoom)"},
        "y": {"type": "integer", "description": "Y coordinate (for click/move/drag/zoom)"},
        "end_x": {"type": "integer", "description": "End X coordinate (drag/zoom only)"},
        "end_y": {"type": "integer", "description": "End Y coordinate (drag/zoom only)"},
        "text": {"type": "string", "description": "Text to type or paste (type/paste_text action)"},
        "key": {"type": "string", "description": "Key to press, e.g. 'Return', 'Escape', 'cmd+c'"},
        "keys": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Keys for hotkey, e.g. ['cmd', 'c']",
        },
        "direction": {
            "type": "string",
            "enum": ["up", "down", "left", "right"],
            "description": "Scroll or page direction",
        },
        "clicks": {"type": "integer", "description": "Number of scroll clicks (default 3)"},
        "target": {
            "type": "string",
            "description": "URL/path/app name for open/launch/activate_app/activate_window",
        },
        "pid": {
            "type": "integer",
            "description": "Target process id. click/type/scroll/screenshot operate on this pid's window without foregrounding.",
        },
        "window_id": {"type": "integer", "description": "Target window id"},
        "title_filter": {
            "type": "string",
            "description": "Case-insensitive substring filter for list_windows/list_apps",
        },
        "visible_only": {
            "type": "boolean",
            "description": "list_windows: only return on-screen windows (default true)",
        },
        "element_token": {
            "type": "string",
            "description": "set_value: target element token from accessibility tree",
        },
        "value": {
            "description": "set_value: value to set (string/number/boolean)",
        },
        "capture_mode": {
            "type": "string",
            "enum": ["vision", "all"],
            "description": "screenshot: 'vision' (screenshot only) or 'all' (screenshot + AX tree)",
        },
    },
    "required": ["action"],
}
