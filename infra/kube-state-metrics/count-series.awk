# Mirror prometheus.relabel.kube_state_metrics in infra/alloy/values.yaml.
/^#/ || NF == 0 { next }
{ raw++ }
/^kube_pod_status_phase\{/ && /[{,]phase="(Running|Succeeded|Unknown)"[,}]/ { next }
{ shipped++ }
END { print raw+0, shipped+0 }
