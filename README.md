# Poetriage v0.2

Poetriage is a configurable, LLM-driven **malware analysis** tool with a web UI. You can run it on your own infrastructure.

![](./images/poetriage.png)


> [!IMPORTANT]
> This product is still in early development.
> The main workflows have been tested, but bugs may arise.
> API changes may and will happen.

If you would be so kind to report them as they pop up, I would be more than happy to fix them!


## Mission

Good sandboxes can get costly, and Malware Analysis on them can be flaky -- malware writers try to constantly dodge automated analysis tools to go "undetected."

Poetriage aims to give assistance in incident response workflows by giving a look at "what this file is" using LLMs. Using an LLM gives the analysis well needed flexibility, and one of the main ideas around Poetriage is enabling automation integrations. When an analyst looks at the ticket with a "suspicious file" included, analysis could have already run in the background, giving a good summarization to the operator of what they're potentially looking at, and if and where they should dig deeper.

Poetriage can also be run completely locally, on premises. If you serve your own model/inference, data never leaves your servers. 

During testing, cost and time per analysis was between 2 - 10 cents USD, and 5 - 20 mins per file, depending on size.

**So why use LLMs?** Thats two-fold. 
1) Automated sandboxes for testing are already available, but as we know, malware developers try to make their work "undetected" by fine tuning against detections. LLM as an investigator aims to give us some flexibility in this regard, as the tools used to detect potentially harmful software are not hard coded in.
2) This is in part a test to see how well we can integrate LLMs into our daily workflows, and an attempt to find where we can reap benefits in using them. They should act as force multiplier, and this project aims as a demo of one potential aspect of that.


## Installation

Configure inference in the admin panel after logging in. `.env` is optional, see `.env.md` for deployment settings.

> [!IMPORTANT]
> Poetriage stores inference credentials in plaintext in the local SQLite database. Protect the `data/` directory and its backups. Use HTTPS when connecting to remote inference providers.

**Upgrading from AppSettings?** Let queued and running analyses finish, stop the API and worker, then back up `data/database.db` and `data/pi-agent/`. Run the following once against the old SQLite database. This resets inference settings and models only. Users, samples, reports and job history are kept.

```sql
BEGIN IMMEDIATE;
DROP TABLE AllowedModels;
DROP TABLE AppSettings;
COMMIT;
```

Restart both services and configure inference again. Remove old inference keys from `.env`.

### Docker Compose

Run this from the repository root:
```sh
docker compose up --build
```

The worker includes Pi and the REMnux MCP server. It uses the Docker socket to recreate the REMnux container before each analysis. Reserve `remnux-pi` for Poetriage or set `PI_REMNUX_CONTAINER` to a dedicated name. The worker removes any existing container with that name.

### Local installation

Install Python 3, Node.js 22 and Docker. Run the API and worker as the same user, with access to Docker. From the repository root:

```sh
# Install Pi, the REMnux MCP server and the report tool
npm install -g @earendil-works/pi-coding-agent@0.85.1 @remnux/mcp-server@0.1.70
npm --prefix pi-report-tool install --omit=dev

# Install dependencies for Python
python3 -m pip install -r requirements.txt

# Build the frontend
npm --prefix api/frontend install
npm --prefix api/frontend run build

# Start the API
python3 -m api.app

# In a second terminal, start the worker
python3 analysis_worker.py
```

> [!CAUTION]
> The local worker runs the agent directly on your machine without a sandbox. The Docker worker also has access to the host's Docker socket. Use a dedicated analysis host.

## Customizing Pi

You can tune `settings.json` and add MCP servers to `mcp.json` under `./data/pi-agent/`. Poetriage manages the REMnux container and timeout, reserves the `poetriage` provider and rewrites `models.json` before each analysis.

## Usage

On first run, Poetriage creates admin credentials in `./data/admin_credentials.txt`. Use them to sign in at `http://localhost:5000`.

![](./images/login.png)

Head over to the admin panel and save your OpenAI-compatible base URL and optional API key. Add a model from discovery. The first one becomes the default. Each saved URL remembers its own key and model choices. Wait for the queue to finish before switching endpoints.

On the dashboard, use the gear next to **Upload sample** to change the model, or keep the default. Drag a file into the box or browse for one, then click **Upload sample**. Poetriage queues the analysis immediately. The worker processes one sample at a time.

![](./images/dashboard.png)

After analysis you can open any file visible to your operator account from the dashboard. It will provide you a summary of the analysis, a risk score, what model was used and options to reanalyze if an error occurred.

To add more operator accounts, navigate to "admin panel" on the top bar, logged in as Admin. You can provision operators, enable/disable accounts, and manage allowed/default analysis models from here. **For now, the passwords can't be reset.** This will change in future.

![](./images/user_mgmt.png)

By default the summaries are private, and tied to the operator account that uploaded the sample. You can however create a shareable, "public" link that allows you to share the summary to anyone. Viewing the public link doesn't require authentication.

## Design principles & concept

Core concept is simple: we use a REMnux container and its MCP to enable Agents to interact with unknown files.

For the harness, instead of coding our own, Pi-agent is used. This enables good customization & maintainability in future, while keeping the agentic part somewhat light weight. This enables us to explore fine tuning the harness for this exact task, further reducing costs and bettering the analysis quality.


## Historical test results

These estimates come from earlier end-to-end runs, not a v0.2 benchmark.

During testing, deepseek v4 flash, GLM 5.3 flash and Ornith 1.5-9B were used. With the former two models, prices per file averaged from 2 cnt USD to 10 cnt USD, depending on size. The average analysis time seems to be roughly five to ten minutes, giving the model "an hourly wage" of ~20-36 cnt/hour, making it an appealing companion in Incident Response tasks.

**Mileage on both may vary** depending on what model you use, and the server it is being run on. 

## Contributing & feedback
If you wish to contribute, open up a pull request.

> [!TIP]
> For any and all feedback (positive, negative, constructive or not) you can contact me on my socials!
