from reviews.forms import ReviewForm


class ProductReviewForm(ReviewForm):
    def __init__(self, *args, **kwargs):
        super(ProductReviewForm, self).__init__(*args, **kwargs)
        self.fields['comment'].required = False
