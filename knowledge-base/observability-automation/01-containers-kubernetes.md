# Containers & Kubernetes for Storage Testing

Modern storage products ship and are tested in containers and Kubernetes. A
senior storage tester deploys storage systems and test harnesses on k8s,
understands the **CSI** storage model, knows why storage runs as **StatefulSets**,
and uses **Chaos Mesh** for fault injection. This file is the working knowledge.

## Docker basics (the parts that matter for storage)

```bash
docker run -d --name minio \
  -p 9000:9000 -p 9001:9001 \
  -v /data/minio:/data \                 # bind mount = host storage into container
  -e MINIO_ROOT_USER=admin -e MINIO_ROOT_PASSWORD=secret \
  --ulimit nofile=1048576:1048576 \       # storage daemons need many fds
  minio/minio server /data --console-address ":9001"

docker stats minio                         # live CPU/mem/IO
docker exec -it minio sh
docker logs -f minio
docker inspect minio | jq '.[0].HostConfig.Memory'   # applied limits
```

Storage-relevant container facts:
- **Volumes vs bind mounts**: named volumes (managed by Docker) vs bind mounts
  (host path). Container *filesystem* is ephemeral — state must live on a volume.
- **Layered (overlay) filesystem** is copy-on-write and NOT for heavy IO; always
  put data on a volume/raw device.
- Containers get their **own cgroup limits and ulimits** — host limits don't
  apply. `--memory`, `--cpus`, `--device`, `--ulimit`.
- For block storage tests you may need `--privileged` or `--device=/dev/nvme1n1`
  to pass raw devices in.

## Kubernetes objects you must know

```
   Deployment (stateless)      StatefulSet (stateful)        DaemonSet (per-node)
        |                            |                              |
     ReplicaSet                 stable pod identity            one pod per node
        |                       (pod-0, pod-1...)              (e.g. CSI node plugin,
      Pods                      + per-pod PVC                   node exporter)
   (1+ containers,              + ordered rollout
    share net+storage)          + stable network id
```

| Object | Use in storage testing |
|--------|------------------------|
| **Pod** | smallest unit; 1+ containers sharing network/volumes |
| **Deployment** | stateless services (test runners, S3 clients) |
| **StatefulSet** | stateful storage (Ceph OSD, etcd, Redis, MinIO) — stable identity + storage |
| **DaemonSet** | node-level agents (CSI node plugin, metrics exporters) |
| **Service** | stable endpoint / load balancing; **Headless Service** for StatefulSet DNS |
| **Job/CronJob** | one-shot/scheduled test or consistency-check runs |
| **ConfigMap/Secret** | config and credentials |

### Why storage runs as StatefulSets (常考)

StatefulSets give what stateful storage needs and Deployments don't:
- **Stable, unique network identity**: `etcd-0`, `etcd-1` with stable DNS — peers
  can find each other for clustering/quorum.
- **Stable persistent storage**: each replica gets its **own** PVC
  (`volumeClaimTemplates`) that follows it across reschedules — pod-0 always
  reattaches to its data.
- **Ordered, graceful deployment/scaling/rolling update** (pod-0 before pod-1) —
  matters for quorum-based systems (etcd, MON) so you don't lose majority.

```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata: { name: etcd }
spec:
  serviceName: etcd          # headless service for stable DNS
  replicas: 3
  selector: { matchLabels: { app: etcd } }
  template:
    metadata: { labels: { app: etcd } }
    spec:
      containers:
      - name: etcd
        image: quay.io/coreos/etcd:v3.5.12
        resources:
          requests: { cpu: "1", memory: 2Gi }
          limits:   { cpu: "2", memory: 4Gi }
        volumeMounts: [{ name: data, mountPath: /var/lib/etcd }]
  volumeClaimTemplates:       # each pod gets its OWN PVC
  - metadata: { name: data }
    spec:
      accessModes: ["ReadWriteOnce"]
      storageClassName: fast-nvme
      resources: { requests: { storage: 20Gi } }
```

## Persistent storage: PV, PVC, StorageClass, CSI

```
   Pod
    |  mounts
    v
   PVC (PersistentVolumeClaim)  -- "I want 20Gi RWO fast storage"
    |  bound to
    v
   PV (PersistentVolume)        -- actual piece of storage
    ^  provisioned by
    |
   StorageClass  -- names a provisioner + parameters (dynamic provisioning)
    |  calls
    v
   CSI driver (Container Storage Interface)  <-- THE plug-in model
    |
    v
   backend storage (Ceph RBD/CephFS, MinIO, cloud disk, NFS...)
```

- **PV**: a cluster resource representing real storage. **PVC**: a user's request
  for storage. Binding matches them.
- **StorageClass**: enables **dynamic provisioning** — a PVC triggers the CSI
  driver to create a PV on demand, with class parameters (replication, IOPS,
  filesystem).
- **Access modes**: `RWO` (single node RW), `ROX` (many read-only), `RWX` (many
  RW — needs a shared FS like CephFS/NFS), `RWOP` (single pod).
- **Reclaim policy**: `Delete` vs `Retain` (keep data after PVC deleted — use
  Retain for data you must not lose in tests).

### CSI (Container Storage Interface) — the model

CSI is the standard plug-in API so any storage system integrates with k8s
without kernel/k8s code changes. Two main components:

```
  +------------------------- CSI driver -------------------------+
  | Controller plugin (Deployment/StatefulSet):                  |
  |   CreateVolume, DeleteVolume, ControllerPublish (attach),    |
  |   CreateSnapshot, ExpandVolume                                |
  | Node plugin (DaemonSet, one per node):                        |
  |   NodeStageVolume (format+mount to node), NodePublishVolume   |
  |   (bind-mount into pod)                                        |
  +---------------------------------------------------------------+
   gRPC, with sidecars: external-provisioner, external-attacher,
   external-snapshotter, node-driver-registrar, csi-resizer
```

XSKY/Ceph expose **Ceph-CSI** (RBD + CephFS) so pods consume Ceph volumes.
Tester duties: provision/attach/mount, snapshot/clone, expand, and verify
behavior on node failure (does the volume re-attach? does RWO fence correctly?).

```bash
kubectl get sc                          # storage classes
kubectl get pv,pvc -A
kubectl describe pvc data-etcd-0        # binding/provisioning events
kubectl get volumesnapshot
```

## Operators

An **Operator** packages operational knowledge (deploy, scale, upgrade, heal) for
a stateful system as a controller + CRDs. **Rook** is the operator that runs Ceph
on k8s; there are operators for etcd, Redis, MinIO, Prometheus, etc. For testing,
operators let you spin up/tear down full storage clusters declaratively and inject
config to reproduce scenarios.

```bash
kubectl get cephcluster -n rook-ceph    # Rook CR managing a Ceph cluster
kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph -s
```

## Resource requests/limits (and why they matter for storage)
- **requests** = guaranteed/scheduled amount; **limits** = hard cap.
- Memory over limit → **OOMKilled** (container restarted). For storage daemons,
  set requests=limits (Guaranteed QoS) to avoid eviction/throttling surprises.
- CPU limit → throttling (CFS), which can spike storage latency.
- Test angle: under-provision deliberately to verify graceful degradation and
  that liveness/readiness probes behave (no crash-loop storms).

## kubectl essentials (the daily 15)

```bash
kubectl get pods -A -o wide                 # where pods run
kubectl describe pod <p>                    # events: scheduling, mount, OOM
kubectl logs <p> -c <container> --previous  # logs incl. last crash
kubectl exec -it <p> -- sh                  # shell in
kubectl get events --sort-by=.lastTimestamp # cluster events timeline
kubectl top pod / kubectl top node          # resource usage (metrics-server)
kubectl rollout status sts/etcd             # rollout progress
kubectl scale sts/redis --replicas=5
kubectl drain <node> --ignore-daemonsets    # simulate node maintenance
kubectl cordon/uncordon <node>              # block/allow scheduling
kubectl port-forward svc/minio 9000:9000    # reach a service locally
kubectl cp <p>:/path ./local                # pull files (logs/cores)
kubectl get pvc -A; kubectl describe pv <v> # storage state
kubectl apply -f manifests/                 # deploy test env
kubectl delete pod <p> --grace-period=0 --force  # hard fault injection
```

## Deploying a test storage cluster (pattern)
1. `StorageClass` + CSI driver installed (or Rook for Ceph).
2. `StatefulSet` for the storage system (etcd/Redis/MinIO/Ceph via operator).
3. `Service`/headless service for discovery.
4. `Job`s for workload generation + consistency checks.
5. Prometheus + Grafana (often via kube-prometheus-stack) for metrics.
6. Chaos Mesh for fault injection.

## Chaos / fault injection in k8s (Chaos Mesh)

Chaos Mesh injects controlled failures via CRDs so tests are declarative and
repeatable. Categories map directly to storage failure modes:

| Chaos type | Simulates | Storage test it enables |
|------------|-----------|-------------------------|
| `PodChaos` (kill/failure) | daemon crash/restart | OSD/etcd/Redis node loss & recovery |
| `NetworkChaos` (delay/loss/partition) | slow/flaky network, split-brain | replication lag, quorum loss, failover |
| `IOChaos` (latency/fault/fill) | slow disk, IO errors, ENOSPC | RocksDB stalls, etcd slow-fsync elections |
| `StressChaos` (CPU/memory) | resource pressure | eviction, OOM, throttling behavior |
| `TimeChaos` | clock skew | leases/timeouts/cert validity |

```yaml
apiVersion: chaos-mesh.org/v1alpha1
kind: NetworkChaos
metadata: { name: partition-etcd }
spec:
  action: partition
  mode: one
  selector:
    namespaces: [storage]
    labelSelectors: { app: etcd }
  direction: both
  duration: "60s"
```
```yaml
apiVersion: chaos-mesh.org/v1alpha1
kind: IOChaos
metadata: { name: slow-disk }
spec:
  action: latency
  mode: one
  selector: { labelSelectors: { app: etcd } }
  volumePath: /var/lib/etcd
  path: "**/*"
  delay: "100ms"
  duration: "120s"
```
The IOChaos example reproduces the etcd "slow disk → leader election churn"
failure from `../components/03-etcd.md` — declaratively and in CI.

## How to TEST with k8s
- **Node failure**: `kubectl delete pod --force` or `drain` a node → verify
  StatefulSet reschedules, PVC re-attaches, cluster reaches quorum/health.
- **Storage failover**: kill the pod holding an RWO volume → confirm fencing then
  clean re-attach on another node (no double-mount corruption).
- **Rolling upgrade**: `rollout` a new image → assert no data loss / quorum kept /
  zero client errors (ordered update is why StatefulSet matters).
- **Chaos suites**: combine NetworkChaos + IOChaos + PodChaos and assert invariants
  (data integrity, eventual `HEALTH_OK`, bounded client error rate).
- **Resource limits**: StressChaos / low limits → verify backpressure, not crash.

## Common pitfalls
- Using a `Deployment` for stateful storage → no stable identity/storage → broken
  clustering and lost data. Use StatefulSet.
- `RWO` volumes assumed shareable — they're single-node; need CephFS/NFS for RWX.
- `Delete` reclaim policy wiping test data you needed for post-mortem; use `Retain`.
- Ignoring container ulimits/cgroup limits (host settings don't apply inside).
- Liveness probe too aggressive → kills a busy-but-healthy storage daemon →
  crash loop misread as a bug.
- Overlay FS / emptyDir used for real IO benchmarks → meaningless numbers.
- Chaos without an invariant check — injecting failure proves nothing unless you
  assert the system survived correctly.

## Interview soundbites
- "Stateful storage runs as a StatefulSet because it needs stable identity, its
  own persistent PVC per replica, and ordered rollout — exactly what quorum
  systems like etcd and Ceph MONs require."
- "CSI is the plug-in contract: a controller plugin handles create/attach/snapshot
  and a node-plugin DaemonSet does stage/mount; Ceph-CSI is how pods consume RBD
  and CephFS, and I test attach/detach/fencing on node failure."
- "PVC→PV→StorageClass→CSI is the chain I trace when a pod is stuck pending —
  usually a provisioning or attach event in `describe`."
- "I use Chaos Mesh to make failures declarative and repeatable in CI — IOChaos
  latency reproduces etcd's slow-disk election churn, NetworkChaos partition
  reproduces quorum loss, all with invariant assertions."
- "Every chaos test pairs a fault with an invariant check (data integrity,
  eventual health, bounded error rate) — injecting failure without asserting
  recovery proves nothing."
- "Containers have their own cgroup/ulimit/QoS, so I set storage daemons to
  Guaranteed QoS (requests=limits) and watch for OOMKilled and CFS throttling
  rather than trusting host settings."
