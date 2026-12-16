# Deployment: Azure VM

AgriVibe is deployed at **http://20.46.181.20:7860**. It runs on one Azure VM with Docker Compose: three
containers (frontend, backend, FieldSat). Only the frontend's port 7860 is open to the internet. SSH (22) is
open only to the developer's own IP address.

The "equivalent virtual server" is an Azure VM on an **Azure for Students** subscription: no credit card, and
US$100 of credit.

| Setting | Value |
|---|---|
| Subscription | Azure for Students (US$100 credit, no card) |
| Region | Japan East (`japaneast`). The student policy allows only a few regions, and OpenAI must serve the region (see [Deployment issue found](#deployment-issue-found)) |
| Image | Ubuntu Server 24.04 LTS |
| VM | `agrivibe-jp` |
| Size | `Standard_B2ls_v2` (2 vCPU, 4 GiB RAM) |
| Admin user | `azureuser` (SSH key login) |
| Public IP | `20.46.181.20` |
| Network security group | `agrivibe-jp-nsg`: rule 300 TCP 22 from `<my-ip>/32` · rule 310 TCP 7860 from Any · nothing else open |
| Resource group | `agrivibe-rg` (everything in one group, both VMs included, so teardown is one command) |

## Deployment issue found

**What we saw.** The first VM was in East Asia (Hong Kong). The containers came up, but the backend's calls to
OpenAI failed with HTTP 403 `unsupported_country_region_territory`, because OpenAI does not serve that region.

**Fix.** The VM was rebuilt in Japan East (`agrivibe-jp`). Before rebuilding, an unauthenticated `curl` to
`api.openai.com` checked that the region is not blocked. The old East Asia VM is stopped (deallocated), so it no
longer uses compute credit, and it is deleted with the rest of `agrivibe-rg` at teardown.

## Model switched from gpt-5.6-luna to gpt-6-luna

The code default, `openai:gpt-5.6-luna`, started returning OpenAI HTTP 403 `model_not_found` for the key's
project. On the bootcamp's instruction the model was switched to `gpt-6-luna` by setting
`CHAT_MODEL=openai:gpt-6-luna` in `.env` on the server (and locally). The code default in `config.py` is
unchanged, so the switch is configuration only; restart the stack after changing `.env`
(`docker compose up -d`). The eval judge has its own setting, `JUDGE_MODEL`, which also defaults to
`gpt-5.6-luna`; the server does not run evals, so it does not need it.

## 1. Create the VM

Done in the Azure portal. The same thing with the Azure CLI:

```bash
az group create --name agrivibe-rg --location japaneast

az vm create \
  --resource-group agrivibe-rg \
  --name agrivibe-jp \
  --image Ubuntu2404 \
  --size Standard_B2ls_v2 \
  --admin-username azureuser \
  --generate-ssh-keys \
  --public-ip-sku Standard \
  --nsg agrivibe-jp-nsg \
  --nsg-rule NONE              # no default "SSH from anywhere" rule; the two rules below are the only ones
```

- [x] Public IP: `20.46.181.20`.

## 2. Network security group: 7860 public, 22 from one IP only

Inbound rules on `agrivibe-jp-nsg`:

| Priority | Name | Port | Protocol | Source | Action |
|---|---|---|---|---|---|
| 300 | SSH | 22 | TCP | `<my-ip>/32` | Allow |
| 310 | agrivibe-frontend | 7860 | TCP | Any | Allow |
| 65000+ | Azure defaults | any | any | Internet | Deny |

The real home IP is not written in this repository. With the CLI:

```bash
az network nsg rule create --resource-group agrivibe-rg --nsg-name agrivibe-jp-nsg \
  --name SSH --priority 300 --direction Inbound --access Allow --protocol Tcp \
  --source-address-prefixes <my-ip>/32 --destination-port-ranges 22

az network nsg rule create --resource-group agrivibe-rg --nsg-name agrivibe-jp-nsg \
  --name agrivibe-frontend --priority 310 --direction Inbound --access Allow --protocol Tcp \
  --source-address-prefixes '*' --destination-port-ranges 7860
```

- [x] 8000 (backend) and 8001 (FieldSat) are **not** opened. They are not published by `compose.yaml` either:
  only the frontend has a `ports:` entry, so the backend and FieldSat are reachable only on the Compose network.
- [ ] If the home IP changes, update rule 300 to the new `/32` instead of widening it.
- Docker writes its own iptables rules and bypasses `ufw`, so the NSG is the firewall that counts.

## 3. Install Docker

```bash
ssh azureuser@20.46.181.20

curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER"     # log out and back in for this to apply
```

- [x] Docker 29.10.2 with the Compose v2 plugin (`docker compose version`).

4 GiB is tight while three images build, so 2 GiB of swap was added to stop the build being killed:

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

- [x] `free -h` shows 2.0Gi of swap.

## 4. Get the code

```bash
git clone https://github.com/rackaushalya/agrivibes.git
cd agrivibes
git checkout main
```

No personal SSH key or GitHub credential is stored on the VM.

## 5. Create `.env` on the server

The `.env` file is never committed and never leaves the VM. It was created on the server with `nano` and
locked down to the owner:

```bash
cp .env.example .env
nano .env
chmod 600 .env
```

It holds:

| Variable | Value |
|---|---|
| `OPENAI_API_KEY` | A key from the OpenAI project that has a spending limit (step 9) |
| `PINECONE_API_KEY` | The Pinecone key |
| `COPERNICUS_CLIENT_ID`, `COPERNICUS_CLIENT_SECRET` | The Copernicus Data Space OAuth client |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | The Langfuse project's keys |
| `MODERATION` | `true`, or `false` if the key gets HTTP 403 from the moderation endpoint |
| `FRONTEND_PORT` | `7860` (also the default) |
| `CHAT_MODEL` | `openai:gpt-6-luna` (see [Model switched](#model-switched-from-gpt-56-luna-to-gpt-6-luna)) |

`LANGFUSE_ENVIRONMENT=production` does not need to be in `.env`: `compose.yaml` sets it for the backend
(`LANGFUSE_ENVIRONMENT: ${LANGFUSE_ENVIRONMENT:-production}`). That keeps the deployed stack's traces apart from
local runs (`development`) in Langfuse.

- [ ] Never print `.env` in a terminal that is being screen-recorded for the demo video.

## 6. Start the stack

```bash
docker compose up -d --build
docker compose ps          # all three services "healthy"
docker compose logs -f backend
```

- [x] `fieldsat`, `backend` and `frontend` all report `healthy`.
- [ ] Open http://20.46.181.20:7860 in a browser and ask "What is the recommended urea rate for Bg 352?".
- [ ] `curl -m 5 http://20.46.181.20:8000/health` from a laptop **fails** (the backend is not public).

## 7. Upload the sample PDFs

The backend port is not published, so copy the PDFs into the backend container and post them from inside it:

```bash
for f in paddy_cultivation_guide.pdf fertiliser_subsidy_circular_2026.pdf minneriya_field_records_2026.pdf; do
  docker compose cp "backend/samples/$f" "backend:/tmp/$f"
done
docker compose exec -T backend python - <<'EOF'
import httpx
docs = {
    "paddy_cultivation_guide.pdf": "cultivation_guide",
    "fertiliser_subsidy_circular_2026.pdf": "policy",
    "minneriya_field_records_2026.pdf": "farm_record",
}
for name, category in docs.items():
    with open(f"/tmp/{name}", "rb") as f:
        r = httpx.post("http://localhost:8000/documents", files={"file": (name, f, "application/pdf")},
                       data={"category": category}, timeout=180)
    print(name, r.status_code)
EOF
docker compose exec -T -u root backend sh -c 'rm -f /tmp/*.pdf'
```

- [ ] Each file prints `201`. If the Pinecone index already has them from local testing, this overwrites them.
- [ ] Only for the Case 3 demo: upload the poisoned PDF the same way (category `cultivation_guide`), and
  remove it afterwards with `backend/scripts/attack_corpus.py remove`.

## 8. Check the deployment

- [ ] Run the manual tests in [evaluation.md](evaluation.md) and paste each Langfuse trace link.
- [ ] In Langfuse, filter on `environment = production` and check traces arrive with `guardrail` scores.
- [x] "Deployed URL" in the root README is set to http://20.46.181.20:7860.

Updating after a new commit:

```bash
cd ~/agrivibes && git pull && docker compose up -d --build
```

Conversations and saved fields live in the backend's memory, so a rebuild or restart clears them.

## 9. Cost control

- [x] **Azure for Students credit.** The subscription runs on US$100 of credit with no card attached. When
  the credit runs out, resources stop; nothing can be charged to a card. Do not upgrade to pay-as-you-go.
- [x] **VM cost.** `Standard_B2ls_v2` in Japan East is about **US$0.054 an hour, roughly US$39.71 a month**
  if it runs all the time, so the credit covers the assessment period with room to spare.
- [x] **Budget alert.** Azure Cost Management budget `agrivibe-budget`: US$20 a month, with an email alert when
  actual cost reaches 80 % (US$16).
- [x] **OpenAI spending limit.** The OpenAI project behind the deployed key has a monthly spending limit.
  AgriVibe also caps each chat turn at 12 model calls and 10 tool calls.
- [ ] **Stop the VM when not needed.** `az vm deallocate -g agrivibe-rg -n agrivibe-jp` stops compute
  charges (the disk and the public IP are still billed). `az vm start` brings it back; the public IP stays
  the same because it is a Standard static IP. Or set an auto-shutdown time on the VM.
- **Other services.** Pinecone and Langfuse on their free tiers; Copernicus within its free monthly
  processing quota.

## 10. Teardown plan

After the viva (date: TODO):

- [ ] Export anything worth keeping: Langfuse traces for the report, screenshots, the eval results.
- [ ] Delete every Azure resource in one go, including both VMs (the stopped East Asia one and `agrivibe-jp`):
  ```bash
  az group delete --name agrivibe-rg --yes
  ```
- [ ] Revoke or rotate the keys the VM held: the OpenAI key, the Pinecone key, the Copernicus OAuth client,
  and the Langfuse keys.
- [ ] Remove the poisoned PDF's chunks from Pinecone if they are still there (`attack_corpus.py remove`).
- [ ] A few days later, check Cost Management shows no further charges.
