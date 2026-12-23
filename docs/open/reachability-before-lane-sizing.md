# reachability-before-lane-sizing

Should `worker-stays-reachable` (`fleet doctor` names the setting that makes a worker drop off the network) be built before `lane-sizing-by-use` (lanes that are booked but idle stop blocking new work)?

It matters because fleet's log shows why 1,308 of 1,340 placements from the prove-land project found no worker: i9b could not be reached while i9a had too few CPU threads free. Half the fleet was missing, and the gate that would say why now sits fifth in line. The evidence and the counts are with the decision `sandboxed-fleet-refuses`.

Recommendation: yes, move it to right after `consumer-ready`. It depends on no other gate, and a worker that is back adds more room than counting the other one's idle lanes better. Until Fili answers, the order stays as it is.
