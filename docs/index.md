# Auctus v2 Documentation Portal

Welcome to the internal engineering documentation for **Auctus v2**—our specialized dataset discovery engine and open-data harvesting pipeline. 

This platform is hosted and managed under our organization credentials to streamline catalog syncing, vector-accelerated dataset searches, and automated metadata profiling.

## 🔗 Quick Links

* **[Try Auctus v2](https://auctus-v2.users.hsrn.nyu.edu/):** the live system, where you can search datasets from NYC and other open data portals and see their descriptions and profiles. Reachable from the NYU network or VPN.
* **[Source code on GitHub](https://github.com/VIDA-NYU/auctus_v2):** the backend, ingestion worker, frontend and these docs. Deployment settings are in [auctus_v2-hsrn-config](https://github.com/VIDA-NYU/auctus_v2-hsrn-config).

---

## 🧭 Document Navigation

Use the top navigation bar or the sidebar menus to explore the system layout:

* **[Architecture Overview](architecture.md):** How the services fit together (OpenSearch, MinIO, Redis/ARQ workers, AutoDDG) and how a dataset flows from a portal to the search results.
* **[Installation & Local Setup](installation.md):** Running Auctus v2 locally with Docker Compose, either fully containerized or with the backend on your machine, and ingesting real data.
* **[Configuration](configuration.md):** Every environment variable and pipeline setting, with defaults.
* **[Deployment (HSRN)](deployment.md):** How images are built and published, and how the HSRN deployment at [auctus-v2.users.hsrn.nyu.edu](https://auctus-v2.users.hsrn.nyu.edu) is updated.
* **[Contributing](contributing.md):** Running Auctus v2 locally with a copy of the live catalog, and deploying your change to the cluster yourself, including how to get access to the cluster.
* **[Catalog Versions](catalog-versions.md):** Uploading profiles and descriptions from an improved profiler or AutoDDG, and showing them on the site without re-ingesting.
* **Reference:** the [Search](api/search.md), [Portals](api/portals.md) and [Datasets](api/datasets.md) APIs, and the [profiler metadata fields](profiler-metadata.md).

---

## 🛠️ Quick Developer Stack Reference

| Service Component | Technology | Default Local Port | Purpose |
| :--- | :--- | :--- | :--- |
| **Frontend Web UI** | React / TailwindCSS (nginx in Docker) | `5173` | Client dashboard & map interfaces |
| **API Gateway** | FastAPI (Python) | `8000` | Search, portals and profile endpoints |
| **Search Engine** | OpenSearch | `9200` | Core catalog index (Keyword & k-NN vector scoring) |
| **Search Dashboard** | OpenSearch Dashboards | `5601` | Cluster administration & index visualization |
| **Task Coordinator**| Redis / ARQ | `6379` | Queue for the ingestion workers |
| **Object Storage** | MinIO | `9000` / `9001` | Full dataset profiles (JSON) |