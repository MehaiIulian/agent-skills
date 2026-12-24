export interface OrderLineItem {
  id: string;
  label: string;
  formattedPrice: string;
}

export interface OrderSummaryProps {
  status: "loading" | "empty" | "error" | "ready";
  items: OrderLineItem[];
  formattedTotal: string;
  errorMessage?: string;
  submitting?: boolean;
  onSubmitOrder: () => void;
  onRetry?: () => void;
}
