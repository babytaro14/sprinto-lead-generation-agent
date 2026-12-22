"""A practice Zoho CRM: just enough of the API to show the sync offline and to test it."""
import json

import httpx


class FakeZoho:
    def __init__(self):
        self.Leads, self.Events, self.calls, self.fail, self.links = {}, {}, [], [], True

    def __call__(self, req):
        path = req.url.path
        if req.url.host.startswith("accounts."):
            self.calls.append(("token", "", dict(x.split("=", 1) for x in req.content.decode().split("&"))))
            f = self.fail.pop(0) if self.fail and self.fail[0][0] == "token" else None
            return f[1] if f else httpx.Response(200, json={"access_token": "t", "api_domain": f"https://www.zohoapis.{req.url.host.split('zoho.')[1]}",
                                                             "expires_in": 3600, "refresh_token": "r"})
        _, _, module, *rest = path.strip("/").split("/")
        body = json.loads(req.content)
        rec, table = body["data"][0], getattr(self, module)
        self.calls.append((req.method, "/".join([module, *rest]), body))
        f = self.fail.pop(0) if self.fail and self.fail[0][0] == module else None
        if f and isinstance(f[1], httpx.Response):
            return f[1]
        if "What_Id" in rec and not self.links:
            return self.no("What_Id")
        if req.method == "PUT":
            if rest[0] not in table:
                return self.no("id")
            rid = rest[0]
        else:
            rid = next((i for i, r in table.items() if rest == ["upsert"] and r["Email"] == rec["Email"]), None) or str(1000 + len(self.Leads) + len(self.Events))
        table[rid] = {**table.get(rid, {}), **rec}
        if f:                            # it arrived, but the answer never came back
            raise f[1]
        return httpx.Response(200, json={"data": [{"code": "SUCCESS", "status": "success", "details": {"id": rid}}]})

    @staticmethod
    def no(field):
        return httpx.Response(400, json={"data": [{"code": "INVALID_DATA", "status": "error", "message": "invalid data", "details": {"api_name": field}}]})
