"""Behaviour types the edge agent can flag. Keep in sync with edge/agent/rules.py."""

EVENT_TYPES: dict[str, dict] = {
    "phone_use": {
        "label": "Phone in hand / in use",
        "group": "Devices",
        "weight": 3.0,
        "hint": "A phone was detected at a student's hands or desk for several seconds.",
    },
    "device_visible": {
        "label": "Other electronic device",
        "group": "Devices",
        "weight": 2.0,
        "hint": "A laptop, tablet or similar device was detected at a seat.",
    },
    "looking_at_neighbour": {
        "label": "Sustained look toward neighbour",
        "group": "Copying",
        "weight": 2.0,
        "hint": "The student's head stayed turned well past their normal posture for several seconds.",
    },
    "repeated_glancing": {
        "label": "Repeated glances sideways",
        "group": "Copying",
        "weight": 1.5,
        "hint": "Several short sideways glances within one minute.",
    },
    "leaning_together": {
        "label": "Heads close together (possible talking)",
        "group": "Communication",
        "weight": 2.0,
        "hint": "Two neighbouring students' heads came much closer than their seated distance and stayed there.",
    },
    "reaching_over": {
        "label": "Hand into neighbour's space (possible passing)",
        "group": "Communication",
        "weight": 2.5,
        "hint": "A student's hand entered the space of the next seat.",
    },
    "left_seat": {
        "label": "Stood up / left seat",
        "group": "Movement",
        "weight": 1.0,
        "hint": "The student moved away from their seat or stood up for a while.",
    },
    "unexpected_person": {
        "label": "Person at an unregistered position",
        "group": "Movement",
        "weight": 1.0,
        "hint": "Someone stayed for a while somewhere that was not a seat at the start of the exam.",
    },
    "camera_obstructed": {
        "label": "Camera blocked or moved",
        "group": "Integrity",
        "weight": 3.0,
        "hint": "The camera image went dark, blurred or changed sharply.",
    },
    "feed_lost": {
        "label": "Camera feed lost",
        "group": "Integrity",
        "weight": 1.0,
        "hint": "The camera stream dropped during the exam. Coverage has a gap.",
    },
}

SEVERITY_WEIGHT = {"low": 0.5, "medium": 1.0, "high": 1.5}
