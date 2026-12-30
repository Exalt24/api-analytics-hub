from scripts.subscribe_shopify_webhooks import CREATE, LIST, TOPICS, main, subscribe

URL = "https://hub.example.test/api/webhooks/shopify"


class Store:
    def __init__(self, have=(), refuse=(), breaks=()):
        self.subs = [(t, u) for t, u in have]
        self.refuse, self.breaks = set(refuse), set(breaks)

    def __call__(self, query, variables=None):
        if query == LIST:
            return {"webhookSubscriptions": {"nodes": [{"topic": t, "endpoint": {"callbackUrl": u}} for t, u in self.subs]}}
        assert query == CREATE
        topic = variables["topic"]
        if topic in self.breaks:
            raise RuntimeError("Shopify refused: not approved for protected customer data")
        if topic in self.refuse:
            return {"webhookSubscriptionCreate": {"userErrors": [{"message": "address is taken"}]}}
        self.subs.append((topic, variables["url"]))
        return {"webhookSubscriptionCreate": {"userErrors": []}}


def test_adds_only_what_is_missing_for_this_address_and_a_second_run_adds_nothing():
    store = Store(have=[("ORDERS_PAID", URL), ("ORDERS_CREATE", "https://someone.else/hook")])
    first = subscribe(store, URL)
    assert first["already"] == ["ORDERS_PAID"] and "ORDERS_CREATE" in first["added"] and len(first["added"]) == len(TOPICS) - 1
    second = subscribe(store, URL)
    assert second["added"] == [] and len(second["already"]) == len(TOPICS)


def test_a_refused_topic_is_said_and_the_others_still_go_in():
    store = Store(refuse={"ORDERS_PAID"}, breaks={"ORDERS_CREATE"})
    result = subscribe(store, URL)
    assert set(result["refused"]) == {"ORDERS_PAID", "ORDERS_CREATE"} and "protected customer data" in result["refused"]["ORDERS_CREATE"]
    assert len(result["added"]) == len(TOPICS) - 2


def test_without_a_token_nothing_is_called(monkeypatch, capsys):
    monkeypatch.delenv("SHOPIFY_ADMIN_TOKEN", raising=False)
    assert main(["--shop", "x.myshopify.com", "--url", URL]) == 2
    assert "SHOPIFY_ADMIN_TOKEN" in capsys.readouterr().err
