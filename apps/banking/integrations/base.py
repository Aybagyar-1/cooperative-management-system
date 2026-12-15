from abc import ABC, abstractmethod

from apps.banking.integrations.responses import BankPaymentResponse


class BankIntegration(ABC):
    """
    Common interface for all supported bank integrations.
    """

    @abstractmethod
    def submit_payment(
        self,
        payment_instruction
    ) -> BankPaymentResponse:
        """Submit an authorized payment."""
        raise NotImplementedError

    @abstractmethod
    def verify_payment(
        self,
        bank_reference: str
    ) -> BankPaymentResponse:
        """Retrieve the latest bank transaction status."""
        raise NotImplementedError

    @abstractmethod
    def verify_webhook(
        self,
        payload: bytes,
        headers: dict
    ) -> bool:
        """Verify the authenticity of a bank notification."""
        raise NotImplementedError
