"""How typed words are read before they are matched. A phone writes a curly apostrophe where a keyboard writes a straight one."""

APOSTROPHES = str.maketrans(dict.fromkeys("\u2018\u2019\u02bc\u2032\u00b4\u0060", "'"))
