import os
import sys

import lobsterdb

query = "products | where prise > 100"
with lobsterdb.Client("http://127.0.0.1:7600", os.environ["LOBSTER_TOKEN"]) as db:
    try:
        db.query(query)
    except lobsterdb.AuthError:
        sys.exit("The token is not valid, or its role is too small")
    except lobsterdb.BusyError:
        sys.exit("The server is busy. Try it again later")
    except lobsterdb.LobsterError as error:
        print(error)
        # The text of the server is for the screen of a developer, and not for a log.
        said = error.server_message()
        if said and (place := said.place_in(query)):
            print(said.message, "at", query[slice(*place)])
            print(said.hint)
