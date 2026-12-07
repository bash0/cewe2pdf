import logging
import logging.config
import os
import sys
import yaml

from .messageCounterHandler import MsgCounterHandler

if os.path.exists('loggerconfig.yaml'):
    with open('loggerconfig.yaml', 'r') as loggeryaml: # this works on all relevant platforms so pylint: disable=unspecified-encoding
        config = yaml.safe_load(loggeryaml.read())
        logging.config.dictConfig(config)
else:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)

# a logger for information we try to "insist" that the user sees
mustsee = logging.getLogger("cewe2pdf.mustsee")

# a logger for configuration, to distinguish that from logging in the album processing
configlogger = logging.getLogger("cewe2pdf.config")

# A focused trace of the page backgrounds and content actually sent to the
# canvas.  It is normally enabled only in developer logger configurations.
page_rendering = logging.getLogger("cewe2pdf.page_rendering")

class ConversionMessageCounters:
    """Count log records for one conversion and detach cleanly afterwards.

    The handlers deliberately count records before logger-level filtering, as
    did the original global handlers.  Their lifetime is now one conversion,
    rather than the whole Python process, so consecutive conversions no longer
    inherit one another's message totals.
    """

    def __init__(self):
        self.root_handler = MsgCounterHandler()
        self.root_handler.setLevel(logging.DEBUG)
        logging.getLogger().addHandler(self.root_handler)

        self.config_handler = MsgCounterHandler()
        self.config_handler.setLevel(logging.DEBUG)
        configlogger.addHandler(self.config_handler)

    def close(self):
        """Detach the handlers once the conversion has reported its totals."""
        logging.getLogger().removeHandler(self.root_handler)
        configlogger.removeHandler(self.config_handler)

    def print_summary(self):
        print("Total message counts, including messages suppressed by logger configuration")
        print(f" cewe2pdf.config: {self.config_handler.messageCountText()}")
        print(f" root:            {self.root_handler.messageCountText()}")
