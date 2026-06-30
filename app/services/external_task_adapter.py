from __future__ import annotations

from app.enums import RollbackPolicy, TriggerSource
from app.schemas.common import ActionCreateRequest, BatchCreateRequest, TaskCreateRequest
from app.schemas.external import ExternalBatchMessage, ExternalReconfigurationTaskMessage


class ExternalTaskAdapter:
    """
    Преобразует внешний task от Decision Engine во внутренние TaskCreateRequest.

    Внешний контракт:
    - 1 external task содержит N batch;
    - 1 batch соответствует 1 устройству.

    Внутренняя модель:
    - 1 internal task соответствует 1 устройству.

    Поэтому:
    1 external task -> N internal task.
    """

    def split_to_internal_tasks(
        self,
        external_task: ExternalReconfigurationTaskMessage,
    ) -> list[TaskCreateRequest]:
        internal_tasks: list[TaskCreateRequest] = []

        for external_batch in external_task.batches:
            device_id = self._get_batch_device_id(external_batch)

            internal_task = TaskCreateRequest(
                name=self._build_task_name(external_task, external_batch),
                description=(
                    f"external_task_id={external_task.id}; "
                    f"external_batch_id={external_batch.id}; "
                    f"criticality={external_batch.criticality}"
                ),
                device_id=device_id,
                rollback_policy=RollbackPolicy.BATCH,
                trigger_source=TriggerSource.QUEUE,
                batches=[
                    BatchCreateRequest(
                        sequence=1,
                        is_critical=external_batch.criticality == "CRITICAL",
                        actions=[
                            ActionCreateRequest(
                                sequence=action_index,
                                action_type=external_action.action_type,
                                params={
                                    **external_action.params,
                                    "_external_task_id": external_task.id,
                                    "_external_batch_id": external_batch.id,
                                    "_external_action_id": external_action.id,
                                    "_criticality": external_batch.criticality,
                                    "_previous_state": external_action.previous_state,
                                    "_target_state": external_action.target_state,
                                },
                                is_critical=external_batch.criticality == "CRITICAL",
                            )
                            for action_index, external_action in enumerate(
                                external_batch.actions,
                                start=1,
                            )
                        ],
                    )
                ],
            )

            internal_tasks.append(internal_task)

        return internal_tasks


    def _build_task_name(
        self,
        external_task: ExternalReconfigurationTaskMessage,
        batch: ExternalBatchMessage,
    ) -> str:
        """
        Human-readable task name used by UI/history.

        For the VLAN creation flow the required display name is exactly
        ``add vlan``. The action_type itself remains canonical ADD_VLAN.
        """
        if batch.actions and all(action.action_type == "ADD_VLAN" for action in batch.actions):
            return "add vlan"

        return f"External task {external_task.id} / batch {batch.id}"

    def _get_batch_device_id(self, batch: ExternalBatchMessage) -> str:
        return batch.actions[0].device_id