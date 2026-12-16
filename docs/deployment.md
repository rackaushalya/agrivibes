# Deployment: Azure VM

AgriVibe runs on one Azure VM with Docker Compose: three containers (frontend, backend, FieldSat). Only the
frontend's port 7860 is open to the internet. SSH (22) is open only to your own IP address.

> Skeleton guide. Values in `<angle brackets>` are yours to fill in. Tick each step off as you go.

| Setting | Value |
|---|---|
| Image | Ubuntu Server 24.04 LTS |
| Size | `Standard_B2s` (2 vCPU, 4 GiB RAM) |
| Inbound rules (NSG) | TCP 7860 from Any · TCP 22 from `<your-ip>/32` only · everything else denied |
| Resource group | `agrivibe-rg` (everything in one group, so teardown is one command) |
| Region | `<region>`, for example the one closest to Sri Lanka that your subscription allows |

## 1. Create the VM

In the Azure portal, or with the Azure CLI (`az login` first):

```bash
az group create --name agrivibe-rg --location <region>

az vm create \
  --resource-group agrivibe-rg \
  --name agrivibe-vm \
  --image Ubuntu2404 \
  --size Standard_B2s \
  --admin-username azureuser \
  --generate-ssh-keys \
  --public-ip-sku Standard \
  --nsg-rule NONE              # no default "SSH from anywhere" rule; we add our own below
```

- [ ] Note the public IP from the output: `<vm-ip>`.

## 2. Network security group: 7860 public, 22 from your IP only

Find your IP with `curl -s https://ifconfig.me`.

```bash
az network nsg rule create --resource-group agrivibe-rg --nsg-name agrivibe-vmNSG \
  --name ssh-from-my-ip --priority 100 --direction Inbound --access Allow --protocol Tcp \
  --source-address-prefixes <your-ip>/32 --destination-port-ranges 22

az network nsg rule create --resource-group agrivibe-rg --nsg-name agrivibe-vmNSG \
  --name agrivibe-frontend --priority 110 --direction Inbound --access Allow --protocol Tcp \
  --source-address-prefixes '*' --destination-port-ranges 7860
```

- [ ] Do **not** open 8000 (backend) or 8001 (FieldSat). They are not published by `compose.yaml` either.
- [ ] If your home IP changes, update `ssh-from-my-ip` instead of widening it.
- Docker writes its own iptables rules and bypasses `ufw`, so the NSG is the firewall that counts.

## 3. Install Docker

```bash
ssh azureuser@<vm-ip>

sudo apt-get update
sudo apt-get install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"     # log out and back in for this to apply
```

4 GiB is tight while three images build. Add 2 GiB of swap so the build is not killed:

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

- [ ] `docker compose version` prints v2.

## 4. Get the code

```bash
git clone https://github.com/<owner>/agrivibes.git
cd agrivibes
git checkout main
```

For a private repository, use a fine-grained GitHub token with read-only access to this one repository, or a
deploy key. Do not copy your personal SSH key to the VM.

## 5. Create `.env` on the server

The `.env` file never goes in git and never leaves the VM. Create it on the server from the template:

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Fill in:

| Variable | Value |
|---|---|
| `OPENAI_API_KEY` | A key from a **separate OpenAI project for the deployment**, with its own budget (step 9) |
| `PINECONE_API_KEY` | Your Pinecone key |
| `COPERNICUS_CLIENT_ID`, `COPERNICUS_CLIENT_SECRET` | Your Copernicus Data Space OAuth client |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | Your Langfuse project's keys |
| `LANGFUSE_ENVIRONMENT` | `production` |
| `MODERATION` | `true`, or `false` if the key gets HTTP 403 from the moderation endpoint |
| `FRONTEND_PORT` | `7860` |

`LANGFUSE_ENVIRONMENT=production` keeps the deployed stack's traces apart from local runs (`development`) in
Langfuse. `compose.yaml` already defaults to `production`; setting it in `.env` makes it explicit.

- [ ] Never print `.env` in a terminal you are screen-recording for the demo video.

## 6. Start the stack

```bash
docker compose up -d --build
docker compose ps          # all three services "healthy"
docker compose logs -f backend
```

- [ ] Open `http://<vm-ip>:7860` in a browser and ask "What is the recommended urea rate for Bg 352?".
- [ ] `curl -m 5 http://<vm-ip>:8000/health` from your laptop **fails** (the backend is not public).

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
- [ ] Fill in "Deployed URL" in the root README: `http://<vm-ip>:7860`.

Updating after a new commit:

```bash
cd ~/agrivibes && git pull && docker compose up -d --build
```

Conversations and saved fields live in the backend's memory, so a rebuild or restart clears them.

## 9. Cost control

- [ ] **Azure for Students credit cap.** The subscription has a spending limit: when the credit runs out,
  resources stop, and nothing is charged to a card. Keep the limit on; do not upgrade to pay-as-you-go.
- [ ] **Budget alert.** Cost Management → Budgets → a monthly budget on `agrivibe-rg` of `<amount>`, with
  email alerts at 50 %, 80 % and 100 %.
- [ ] **Stop the VM when not needed.** `az vm deallocate -g agrivibe-rg -n agrivibe-vm` stops compute
  charges (the disk and the public IP are still billed). `az vm start` brings it back; the public IP stays
  the same because it is a Standard static IP. Or set an auto-shutdown time on the VM.
- [ ] **OpenAI limit.** A separate project for the deployment, with a monthly budget and usage alerts in the
  OpenAI dashboard. AgriVibe also caps each chat turn at 12 model calls and 10 tool calls.
- [ ] **Other services.** Pinecone and Langfuse on their free tiers; Copernicus within its free monthly
  processing quota.
- [ ] `Standard_B2s` costs roughly US$30–40 a month if it runs all the time. Check the Azure pricing
  calculator for your region.

## 10. Teardown plan

After the assessment (date: `<date>`):

- [ ] Export anything you want to keep: Langfuse traces for the report, screenshots, the eval results.
- [ ] Delete every Azure resource in one go:
  ```bash
  az group delete --name agrivibe-rg --yes
  ```
- [ ] Revoke or rotate the keys the VM held: the OpenAI deployment project's key, the Pinecone key, the
  Copernicus OAuth client, and the Langfuse keys.
- [ ] Remove the poisoned PDF's chunks from Pinecone if they are still there (`attack_corpus.py remove`).
- [ ] Remove the VM's deploy key or token from GitHub.
- [ ] A few days later, check Cost Management shows no further charges.
