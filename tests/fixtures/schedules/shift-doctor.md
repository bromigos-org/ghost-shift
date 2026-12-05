---
name: Shift doctor
when: hourly :20
kind: doctor
tools: [github-read, lab-read]
lab_repo: lab
lab_ignore: ["*other-co*", "paused-*"]   # another company's workloads in the same lab; a paused product
may_file: 4
repos: any
visibility: any
ghost_role: ci_doctor
---
Write the opening of this hour's shift doctor digest from `findings.md`: the most important thing first, with its number and its link.
