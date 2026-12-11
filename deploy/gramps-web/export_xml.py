"""Inside the Gramps Web container: export the tree as Gramps XML (for backups).

    docker cp deploy/gramps-web/export_xml.py gramps-web-grampsweb-1:/tmp/
    docker exec gramps-web-grampsweb-1 python /tmp/export_xml.py /tmp/tree.gramps
"""
import sys
import warnings

warnings.filterwarnings("ignore")

from gramps.cli.user import User
from gramps.gen.plug import BasePluginManager
from gramps_webapi.app import create_app
from gramps_webapi.dbmanager import WebDbManager

out = sys.argv[1]
app = create_app()
with app.app_context():
    db = WebDbManager(name=app.config["TREE"]).get_db().db
    pm = BasePluginManager.get_instance()
    plugin = next(p for p in pm.get_export_plugins() if p.get_extension() == "gramps")
    ok = plugin.get_export_function()(db, out, User())
    print("Gramps XML:", out, "done" if ok else "FAILED")
    sys.exit(0 if ok else 1)
