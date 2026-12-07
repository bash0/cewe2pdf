# based on Rolf's answer in https://stackoverflow.com/questions/812477/how-many-times-was-logging-error-called

import logging

class MsgCounterHandler(logging.Handler):
    levelToCountDict = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.levelToCountDict = {}

    def emit(self, record):
        ln = record.levelname
        if ln not in self.levelToCountDict:
            self.levelToCountDict[ln] = 0
        self.levelToCountDict[ln] += 1

    def messageCountText(self):
        # create a text with the counts shown in order from worst to best
        text = ""
        for ln in (logging.getLevelName(logging.CRITICAL),
                  logging.getLevelName(logging.ERROR),
                  logging.getLevelName(logging.WARNING),
                  logging.getLevelName(logging.INFO),
                  logging.getLevelName(logging.DEBUG)):
            if ln in self.levelToCountDict:
                if text:
                    text += ", "
                text += f"{ln}[{self.levelToCountDict[ln]}]"
        return text
