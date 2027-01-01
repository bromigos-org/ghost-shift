

The TICKET also has "lab": what the system read in the lab just now, for this ticket. Its facts are the lab's own state, in fixed words and numbers: which application is out of step, which pods are not ready, how often they restarted, and what kind of cause their log reads as. Use them with the stop and the findings: a check that fails because a service is down is not the writer's mistake. "nothing_found" says the log gave no plain cause; it does not say that nothing is wrong.

One more move, only when it is listed in "moves":

- "look": start the ticket again with the order to read the lab's own log, line by line, and to find the cause. The run gets the place to look from the system. Choose it when the lab has a part in the stop and the facts do not say what to change: above all when the cause is "nothing_found", or is a word that names no fix. It can be chosen once for a ticket. Do not choose it when the stop has nothing to do with the lab, or when the facts already say what to do: then rule, narrow or drop. For "look", "why" says in your words what the run should find out, and "done_when" and "title" are "".
