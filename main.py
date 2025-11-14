from flask import Flask, request, jsonify
from googleapiclient import discovery
from google.cloud import monitoring_v3, logging
import datetime, os

app = Flask(__name__)
project = os.getenv("PROJECT_ID")  # set in Cloud Run env
compute = discovery.build('compute', 'v1')
monitoring_client = monitoring_v3.MetricServiceClient()
logger = logging.Client().logger("vm-auto-stop")

# Parameters
CPU_THRESHOLD = float(os.getenv("CPU_THRESHOLD", "5.0"))  # percent
HOURS_WINDOW = int(os.getenv("HOURS_WINDOW", "3"))
SKIP_LABEL_KEY = os.getenv("SKIP_LABEL_KEY", "auto-stop")  # label key to skip if "false"

def avg_cpu_util(project_id, zone, instance_id):
    now = datetime.datetime.utcnow()
    interval = monitoring_v3.TimeInterval(
        end_time=now,
        start_time=now - datetime.timedelta(hours=HOURS_WINDOW)
    )
    cpu_metric = 'compute.googleapis.com/instance/cpu/utilization'
    filter_str = f'metric.type="{cpu_metric}" AND resource.labels.instance_id="{instance_id}"'
    results = monitoring_client.list_time_series(
        request={
            "name": f"projects/{project_id}",
            "filter": filter_str,
            "interval": interval,
            "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL
        }
    )
    points = []
    for ts in results:
        for p in ts.points:
            # CPU util is 0.0 - 1.0
            val = p.value.double_value
            points.append(val * 100.0)
    if not points:
        return 0.0
    return sum(points) / len(points)

def stop_instance(project_id, zone, instance_name):
    req = compute.instances().stop(project=project_id, zone=zone, instance=instance_name)
    return req.execute()

@app.post("/")
def handler():
    # Pub/Sub message body is not used for logic; trigger is enough
    stopped = []
    # list zones for the project (or hardcode list); here we list via API
    zone_list = compute.zones().list(project=project).execute().get('items', [])
    zones = [z['name'] for z in zone_list]
    for zone in zones:
        resp = compute.instances().list(project=project, zone=zone).execute()
        items = resp.get('items', [])
        for inst in items:
            name = inst['name']
            labels = inst.get('labels', {})
            # skip if label exists and is "false"
            if labels.get(SKIP_LABEL_KEY, "true").lower() == "false":
                continue
            instance_id = inst['id']
            avg_cpu = avg_cpu_util(project, zone, instance_id)
            logger.log_text(f"Instance {name} in {zone} avg_cpu={avg_cpu:.2f}")
            if avg_cpu < CPU_THRESHOLD:
                stop_instance(project, zone, name)
                stopped.append({"name": name, "zone": zone, "avg_cpu": avg_cpu})
                logger.log_text(f"Stopped instance {name} zone={zone} avg_cpu={avg_cpu:.2f}")
    return jsonify({"stopped": stopped}), 200

