### Changed

- A job that finds another render holding the GPU lock now runs beside it instead of waiting for
  the whole card: it takes a share slot (`gpu.lock.share-N`, `GMS_GPU_SHARE_SLOTS`, default 1)
  when nvidia-smi reports at least `GMS_GPU_SHARE_MIN_FREE_MIB` (default 3072) MiB free. The
  render keeps its lock and gets the whole card back when the sharer finishes. A foreign holder
  (local inference) is never shared, and with no slot or too little VRAM the job queues as
  before. `status` lists the sharers under `machine.gpu.sharing`.
