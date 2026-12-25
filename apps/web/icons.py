"""Desenhos do mapa dos sonhos: nome e traço, em uma área de 24 por 24."""

DREAM_ICONS = {
    "casa": ("Casa", "M4 11 12 4l8 7v9h-5v-6H9v6H4z"),
    "coracao": (
        "Coração",
        "M12 20 4.5 12.5a4.6 4.6 0 0 1 6.5-6.5l1 1 1-1a4.6 4.6 0 0 1 6.5 6.5z",
    ),
    "maleta": ("Maleta", "M4 8h16v11H4zM9 8V5h6v3M4 13h16"),
    "livro": ("Livro", "M12 6c-2-1.5-5-2-8-1.5V18c3-.5 6 0 8 1.5 2-1.5 5-2 8-1.5V4.5C17 4 14 4.5 12 6zM12 6v13.5"),
    "folha": ("Folha", "M5 19C5 10 10 5 20 4c0 10-5 15-13 14M5 19l7-8"),
    "aviao": ("Avião", "M21 3 3 10.5l6.5 3L12.5 20zM9.5 13.5 21 3"),
    "moeda": ("Moeda", "M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 8v8M9.5 10h4a1.5 1.5 0 0 1 0 3h-3"),
    "sacola": ("Sacola", "M5 8h14l1 12H4zM9 11V7a3 3 0 0 1 6 0v4"),
    "estrela": (
        "Estrela",
        "m12 4 2.4 5 5.6.700-4.1 3.8 1.1 5.5-5-2.8-5 2.8 1.1-5.5L4 9.7 9.6 9z",
    ),
}
AREA_ICONS = {
    "HOME": "casa",
    "FAMILY": "coracao",
    "CAREER": "maleta",
    "GROWTH": "livro",
    "HEALTH": "folha",
    "TRAVEL": "aviao",
    "MONEY": "moeda",
    "OTHER": "estrela",
}


def get_icon_path(dream) -> str:
    key = dream.icon if dream.icon in DREAM_ICONS else AREA_ICONS.get(dream.area, "estrela")
    return DREAM_ICONS[key][1]
