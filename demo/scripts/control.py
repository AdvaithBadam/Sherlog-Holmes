import argparse
import json
import os

import httpx


def main():
    parser = argparse.ArgumentParser(description="Control the local Order Service pool fault.")
    parser.add_argument("action", choices=("status", "inject", "reset"))
    parser.add_argument("--order-url", default=os.getenv("ORDER_URL", "http://127.0.0.1:8004"))
    args = parser.parse_args()
    method = "GET" if args.action == "status" else "POST"
    try:
        with httpx.Client(timeout=35, trust_env=False) as client:
            response = client.request(method, f"{args.order_url.rstrip('/')}/fault/{args.action}")
            response.raise_for_status()
            print(json.dumps(response.json()))
    except httpx.HTTPError as exc:
        parser.exit(1, f"Control request failed: {exc}\n")


if __name__ == "__main__":
    main()
